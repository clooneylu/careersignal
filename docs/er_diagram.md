# CareerSignal data model: ER diagrams

Diagrams are Mermaid. GitHub renders them in the browser; for slides, open this file on GitHub and screenshot each diagram.

## 1. Conceptual model (entities and how they relate, no columns)

```mermaid
erDiagram
    OCCUPATION ||--o{ OCCUPATION_SECTOR_MAP : "is mapped to"
    SECTOR ||--o{ OCCUPATION_SECTOR_MAP : "groups"
    SECTOR ||--o{ SECTOR_POSTING_INDEX : "has hiring trend"
    STATE ||--o{ STATE_POSTING_INDEX : "has hiring trend"
    STATE ||--o{ LAYOFF_NOTICE : "is filed in"
    INDUSTRY ||--o{ LAYOFF_NOTICE : "employer classified in"
    INDUSTRY ||--o{ JOLTS_MEASURE : "is measured by"
    OCCUPATION ||--o{ JOB_POSTING : "is advertised as"
    OCCUPATION ||--o{ WAGE_STAT : "is paid per"
    MONTH ||--o{ LAYOFF_NOTICE : "when"
    MONTH ||--o{ JOLTS_MEASURE : "when"
    MONTH ||--o{ SECTOR_POSTING_INDEX : "when"
    MONTH ||--o{ STATE_POSTING_INDEX : "when"
    OCCUPATION }o--o{ SKILL : "requires (Neo4j graph)"
    ETL_RUN ||--o{ REJECTED_ROW : "records"
```

Reading it: an **occupation** carries an AI-usage score (Anthropic Economic Index) and is linked to a hiring-trend **sector** through a heuristic bridge. **Layoff notices** (WARN) belong to a state, a month and, when the employer can be classified, an industry. **JOLTS** gives official openings and layoffs per industry per month. **Skills** live in Neo4j, where occupations share skills and so become "adjacent". Audit tables (ETL runs, rejected rows) and the data catalog sit outside the analytical model.

## 2. Logical model (tables, keys, relationships)

```mermaid
erDiagram
    dim_date {
        int date_key PK "YYYYMM"
        date month_start UK
        smallint year
        tinyint quarter
        tinyint month
    }
    dim_state {
        smallint state_key PK
        char2 state_abbr UK
        varchar state_name
        char2 fips_code
        varchar region
    }
    dim_industry {
        smallint industry_key PK
        varchar naics_sector UK
        varchar sector_name
    }
    dim_occupation {
        int occupation_key PK
        char7 soc_code "UK with index_release"
        varchar title
        varchar major_group
        decimal ai_usage_share
        decimal automation_share
        decimal augmentation_share
        tinyint exposure_quartile
        date index_release
        date valid_from
        date valid_to
        bool is_current "SCD type 2"
    }
    dim_sector {
        smallint sector_key PK
        varchar sector_name UK
    }
    map_soc_sector {
        char7 soc_code PK
        smallint sector_key FK
    }
    fact_layoff {
        bigint notice_id PK
        varchar company_name "degenerate dim"
        smallint state_key FK
        int date_key FK
        smallint industry_key FK "nullable"
        date notice_date
        date effective_date
        int employees_affected
        varchar notice_type
        char32 dedupe_key UK "generated MD5"
    }
    fact_jolts {
        smallint industry_key PK,FK
        int date_key PK,FK
        int job_openings
        int hires
        int layoffs_discharges
        int quits
    }
    fact_posting_index_sector {
        smallint sector_key PK,FK
        int date_key PK,FK
        decimal total_index
        decimal new_index
        tinyint days_in_month
    }
    fact_posting_index_state {
        smallint state_key PK,FK
        int date_key PK,FK
        decimal total_index
        tinyint days_in_month
    }
    fact_job_posting {
        int occupation_key PK,FK
        smallint state_key PK,FK
        int date_key PK,FK
        int posting_count
        int entry_level_count
        decimal median_salary
    }
    fact_oews {
        int occupation_key PK,FK
        smallint state_key PK,FK
        int date_key PK,FK
        int employment
        decimal median_wage
    }
    etl_run_log {
        bigint run_id PK
        varchar source_name
        enum layer
        datetime started_at
        datetime finished_at
        int rows_in
        int rows_passed
        int rows_rejected
        enum status
    }
    dq_reject {
        bigint reject_id PK
        bigint run_id FK
        varchar target_table
        varchar rule_name
        json row_payload
        datetime rejected_at
    }
    data_catalog {
        varchar dataset_name PK
        varchar owner
        varchar source_url
        varchar license
        varchar refresh_policy
        date last_accessed
        varchar sensitivity
        varchar retention
        varchar pii_handling
    }

    dim_state ||--o{ fact_layoff : state_key
    dim_date ||--o{ fact_layoff : date_key
    dim_industry |o--o{ fact_layoff : industry_key
    dim_industry ||--o{ fact_jolts : industry_key
    dim_date ||--o{ fact_jolts : date_key
    dim_sector ||--o{ map_soc_sector : sector_key
    dim_sector ||--o{ fact_posting_index_sector : sector_key
    dim_date ||--o{ fact_posting_index_sector : date_key
    dim_state ||--o{ fact_posting_index_state : state_key
    dim_date ||--o{ fact_posting_index_state : date_key
    dim_occupation ||--o{ fact_job_posting : occupation_key
    dim_state ||--o{ fact_job_posting : state_key
    dim_date ||--o{ fact_job_posting : date_key
    dim_occupation ||--o{ fact_oews : occupation_key
    dim_state ||--o{ fact_oews : state_key
    dim_date ||--o{ fact_oews : date_key
    etl_run_log ||--o{ dq_reject : run_id
```

Notes for the discussion:

- **Galaxy (fact constellation) schema:** 4 conformed dimensions (`dim_date`, `dim_state`, `dim_industry`, `dim_occupation`) shared by several fact tables, plus `dim_sector`, which belongs to the Indeed facts.
- **`map_soc_sector` is a soft link.** `soc_code` is not a foreign key to `dim_occupation`, because `dim_occupation` is SCD type 2 (the same SOC code can appear once per index release, so it is not unique there). Queries join on `soc_code` and filter `is_current`.
- **Normalization (3NF):** every non-key column depends on the key only. State and industry attributes live once in their dimensions. `company_name` stays in `fact_layoff` as a degenerate dimension (no other attributes are kept for employers).
- **Grain:** `fact_layoff` = one WARN notice; `fact_jolts` = industry x month; `fact_posting_index_sector` = sector x month; `fact_posting_index_state` = state x month; `fact_job_posting` and `fact_oews` are modeled but not loaded (Adzuna is paid; OEWS optional).
- **Audit and governance tables** (`etl_run_log`, `dq_reject`, `data_catalog`) are not joined to facts. `dq_reject.run_id` ties each rejected row to the pipeline run that rejected it.

## 3. Non-relational model (Neo4j Aura)

```mermaid
graph LR
    O1["(:Occupation) soc_code, title"] -- "REQUIRES {importance, level}" --> S["(:Skill) name"]
    O2["(:Occupation) another occupation"] -- "REQUIRES {importance, level}" --> S
```

Two occupations are **adjacent** when they require many of the same skills. The app ranks them by Jaccard overlap, `shared skills / (skills of A + skills of B - shared)`, with a Cypher query. This is a graph access pattern (variable-length neighborhoods on shared nodes) that would need self-joins on a many-to-many table in MySQL. Size: 867 occupations, 33 skills, 4,353 edges (edges kept when importance is at least 3.5).
