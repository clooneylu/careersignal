-- CareerSignal: analytical queries (MySQL 8). Findings are CORRELATIONS only, never causes.
-- Window: last 12 complete months = date_key 202511..202610. Indeed index: 100 = 2020-02-01.
-- Run order matters only for the optimization section at the bottom.

-- =====================================================================================
-- Q1. Which occupations use AI the most, and how have postings in their sector moved?
-- Business question: Q1 (AI usage by occupation) + context for job seekers.
-- Techniques: 4-table join through the SOC->sector bridge, self-join on the fact table
--             for two time points, RANK() window function.
-- Caveat: occupation->sector mapping is a heuristic; ai_usage_share is a % of Claude usage.
-- =====================================================================================
SELECT RANK() OVER (ORDER BY o.ai_usage_share DESC)             AS ai_rank,
       o.soc_code,
       o.title,
       ROUND(o.ai_usage_share, 2)                               AS ai_usage_pct,
       s.sector_name,
       ROUND(100 * (cur.total_index / base.total_index - 1), 1) AS sector_postings_change_pct
FROM dim_occupation o
JOIN map_soc_sector m              ON m.soc_code = o.soc_code
JOIN dim_sector s                  ON s.sector_key = m.sector_key
JOIN fact_posting_index_sector cur  ON cur.sector_key = s.sector_key  AND cur.date_key  = 202610
JOIN fact_posting_index_sector base ON base.sector_key = s.sector_key AND base.date_key = 202210
WHERE o.is_current
ORDER BY ai_rank
LIMIT 15;

-- =====================================================================================
-- Q2. Do sectors with higher AI exposure show weaker posting trends? (Q2, reframed)
-- (Indeed has no entry-level split, so this compares overall postings by exposure group.)
-- Techniques: CTE chain, aggregate per sector, NTILE(4) window to form exposure groups.
-- Only sectors with >= 5 mapped occupations are used so a sector average is not 1-2 jobs.
-- =====================================================================================
WITH sector_exposure AS (
    SELECT s.sector_key, s.sector_name,
           AVG(o.ai_usage_share) AS avg_ai_pct,
           COUNT(*)              AS n_occupations
    FROM dim_sector s
    JOIN map_soc_sector m    ON m.sector_key = s.sector_key
    JOIN dim_occupation o    ON o.soc_code = m.soc_code AND o.is_current
    GROUP BY s.sector_key, s.sector_name
    HAVING COUNT(*) >= 5
),
sector_trend AS (
    SELECT e.sector_name, e.avg_ai_pct, e.n_occupations,
           100 * (cur.total_index / base.total_index - 1) AS postings_change_pct,
           NTILE(4) OVER (ORDER BY e.avg_ai_pct)          AS exposure_group   -- 1 = lowest
    FROM sector_exposure e
    JOIN fact_posting_index_sector cur  ON cur.sector_key  = e.sector_key AND cur.date_key  = 202610
    JOIN fact_posting_index_sector base ON base.sector_key = e.sector_key AND base.date_key = 202210
)
SELECT exposure_group,
       COUNT(*)                          AS sectors,
       ROUND(AVG(avg_ai_pct), 3)         AS avg_ai_usage_pct,
       ROUND(AVG(postings_change_pct), 1) AS avg_postings_change_pct,
       GROUP_CONCAT(sector_name ORDER BY avg_ai_pct DESC SEPARATOR ' | ') AS sectors_in_group
FROM sector_trend
GROUP BY exposure_group
ORDER BY exposure_group;

-- =====================================================================================
-- Q3. Layoffs by state vs. each state's posting trend (Q3).
-- Techniques: CTE aggregation over the layoff fact, two joins to the state posting fact,
--             RANK() window. This is also the query we OPTIMIZE below.
-- Caveat: WARN counts notices (some are advance notices); states differ in size (no per-capita here).
-- =====================================================================================
WITH layoffs_12m AS (
    SELECT state_key, SUM(employees_affected) AS employees_affected, COUNT(*) AS notices
    FROM fact_layoff
    WHERE date_key BETWEEN 202511 AND 202610
    GROUP BY state_key
)
SELECT RANK() OVER (ORDER BY l.employees_affected DESC)         AS layoff_rank,
       st.state_abbr,
       l.employees_affected,
       l.notices,
       ROUND(cur.total_index, 1)                                AS postings_index_now,
       ROUND(100 * (cur.total_index / base.total_index - 1), 1) AS postings_change_since_2022_10_pct
FROM layoffs_12m l
JOIN dim_state st                  ON st.state_key = l.state_key
JOIN fact_posting_index_state cur  ON cur.state_key  = l.state_key AND cur.date_key  = 202610
JOIN fact_posting_index_state base ON base.state_key = l.state_key AND base.date_key = 202210
ORDER BY layoff_rank
LIMIT 15;

-- =====================================================================================
-- Q4. Industry layoffs: official BLS JOLTS vs. WARN notices mapped to the same industry (Q3).
-- Techniques: aggregate fact, LEFT JOIN to a pre-aggregated derived table, ratio metric.
-- Caveat: only ~32% of WARN employers map to an industry (keyword guess); JOLTS is in thousands
--         and national; WARN is notices of planned layoffs. Treat WARN here as directional.
-- =====================================================================================
SELECT i.sector_name,
       SUM(j.layoffs_discharges)                               AS jolts_layoffs_thousands,
       SUM(j.job_openings)                                     AS jolts_openings_thousands,
       ROUND(SUM(j.layoffs_discharges) / SUM(j.job_openings), 3) AS layoffs_per_opening,
       w.warn_employees,
       w.warn_notices
FROM dim_industry i
JOIN fact_jolts j ON j.industry_key = i.industry_key AND j.date_key BETWEEN 202511 AND 202610
LEFT JOIN (
    SELECT industry_key, SUM(employees_affected) AS warn_employees, COUNT(*) AS warn_notices
    FROM fact_layoff
    WHERE date_key BETWEEN 202511 AND 202610 AND industry_key IS NOT NULL
    GROUP BY industry_key
) w ON w.industry_key = i.industry_key
GROUP BY i.industry_key, i.sector_name, w.warn_employees, w.warn_notices
ORDER BY layoffs_per_opening DESC;

-- =====================================================================================
-- OPTIMIZATION (Q3's inner aggregation): filter on a date range, group by state.
-- The existing index ix_layoff_state_date is (state_key, date_key): it cannot narrow a
-- date-only range. A covering index led by date_key lets MySQL range-scan and read
-- employees_affected from the index without touching table rows.
-- Evidence: EXPLAIN ANALYZE before/after is saved in docs/optimization_evidence.md.
-- =====================================================================================
-- BEFORE:  EXPLAIN ANALYZE <the layoffs_12m query>;
-- CHANGE (applied to the live database and added to schema.sql):
-- CREATE INDEX ix_layoff_date_state_emp ON fact_layoff (date_key, state_key, employees_affected);
-- AFTER:   EXPLAIN ANALYZE <the layoffs_12m query>;
