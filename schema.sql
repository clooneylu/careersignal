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
  -- NULL-safe dedupe key: MySQL treats NULLs in a UNIQUE key as distinct, which let re-loads duplicate
  -- notices with a missing effective_date / employees_affected. This hash makes INSERT IGNORE truly idempotent.
  dedupe_key         CHAR(32) AS (MD5(CONCAT_WS('|', company_name, state_key,
                         IFNULL(effective_date,''), IFNULL(employees_affected,'')))) STORED,
  UNIQUE KEY uq_notice_hash (dedupe_key),
  UNIQUE KEY uq_notice (company_name, state_key, effective_date, employees_affected),
  KEY ix_layoff_state_date (state_key, date_key),
  KEY ix_layoff_date_state_emp (date_key, state_key, employees_affected),  -- covering index for date-range aggregates (see docs/optimization_evidence.md)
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

-- ---------- Indeed Hiring Lab job-postings index (added; replaces paid Adzuna as the trend source) ----------
-- Index values: 100 = 2020-02-01 baseline (seasonally adjusted, 7-day trailing avg). Monthly = mean of daily values.
CREATE TABLE IF NOT EXISTS dim_sector (
  sector_key  SMALLINT AUTO_INCREMENT PRIMARY KEY,
  sector_name VARCHAR(80) NOT NULL,
  UNIQUE KEY uq_sector_name (sector_name)
) ENGINE=InnoDB;

-- Heuristic bridge: each SOC code -> one Indeed sector (longest-prefix rules in 08_load_indeed.py)
CREATE TABLE IF NOT EXISTS map_soc_sector (
  soc_code   CHAR(7) PRIMARY KEY,
  sector_key SMALLINT NOT NULL,
  CONSTRAINT fk_ms_sector FOREIGN KEY (sector_key) REFERENCES dim_sector(sector_key)
) ENGINE=InnoDB;

-- Grain: sector x month (US national)
CREATE TABLE IF NOT EXISTS fact_posting_index_sector (
  sector_key  SMALLINT NOT NULL,
  date_key    INT NOT NULL,
  total_index DECIMAL(8,2),
  new_index   DECIMAL(8,2),
  days_in_month TINYINT,
  PRIMARY KEY (sector_key, date_key),
  CONSTRAINT fk_pis_sector FOREIGN KEY (sector_key) REFERENCES dim_sector(sector_key),
  CONSTRAINT fk_pis_date   FOREIGN KEY (date_key)   REFERENCES dim_date(date_key)
) ENGINE=InnoDB;

-- Grain: state x month
CREATE TABLE IF NOT EXISTS fact_posting_index_state (
  state_key   SMALLINT NOT NULL,
  date_key    INT NOT NULL,
  total_index DECIMAL(8,2),
  days_in_month TINYINT,
  PRIMARY KEY (state_key, date_key),
  CONSTRAINT fk_pst_state FOREIGN KEY (state_key) REFERENCES dim_state(state_key),
  CONSTRAINT fk_pst_date  FOREIGN KEY (date_key)  REFERENCES dim_date(date_key)
) ENGINE=InnoDB;

-- ---------- Users (run as admin; replace passwords, never commit them) ----------
-- CREATE USER 'team_rw'@'%' IDENTIFIED BY '<password>';
-- GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP ON careersignal.* TO 'team_rw'@'%';
-- CREATE USER 'app_ro'@'%' IDENTIFIED BY '<password>';
-- GRANT SELECT ON careersignal.* TO 'app_ro'@'%';
