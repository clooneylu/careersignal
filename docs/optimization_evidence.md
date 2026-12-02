# Query optimization evidence (MySQL 8.4 on RDS db.t4g.micro)

**Query optimized:** the layoff aggregation inside Q3 in `sql/analytics.sql`

```sql
SELECT state_key, SUM(employees_affected) AS employees_affected, COUNT(*) AS notices
FROM fact_layoff
WHERE date_key BETWEEN 202511 AND 202610
GROUP BY state_key;
```

Table size: `fact_layoff` = 58,412 rows; the query reads 3,857 of them.

**Change:**

```sql
CREATE INDEX ix_layoff_date_state_emp ON fact_layoff (date_key, state_key, employees_affected);
ANALYZE TABLE fact_layoff;
```

Why: the existing `ix_layoff_state_date (state_key, date_key)` is led by `state_key`, so it cannot narrow a
date-only range. MySQL fell back to the single-column FK index `fk_ly_date`, which holds only `date_key`, so
every matching row needed a lookup into the table to read `state_key` and `employees_affected`.
The new index starts with `date_key` and contains every column the query needs, so it is a *covering* range scan.

## EXPLAIN ANALYZE, before

```
-> Table scan on <temporary>  (actual time=9.14..9.14 rows=48 loops=1)
    -> Aggregate using temporary table  (actual time=9.14..9.14 rows=48 loops=1)
        -> Index range scan on fact_layoff using fk_ly_date over (202511 <= date_key <= 202610),
           with index condition  (cost=1736 rows=3857) (actual time=0.346..7.49 rows=3857 loops=1)
```

## EXPLAIN ANALYZE, after

```
-> Table scan on <temporary>  (actual time=3.95..3.95 rows=48 loops=1)
    -> Aggregate using temporary table  (actual time=3.95..3.95 rows=48 loops=1)
        -> Filter: (fact_layoff.date_key between 202511 and 202610)  (cost=781 rows=3857) (actual time=0.0866..2.06 rows=3857 loops=1)
            -> Covering index range scan on fact_layoff using ix_layoff_date_state_emp
               over (202511 <= date_key <= 202610)  (cost=781 rows=3857) (actual time=0.0852..1.67 rows=3857 loops=1)
```

## Result

| Metric | Before | After | Change |
|---|---|---|---|
| Access path | range scan on `fk_ly_date` + table lookups | **covering** index range scan | no table access |
| Optimizer cost | 1736 | 781 | 2.2x lower |
| Server time, whole query (EXPLAIN ANALYZE, 2 runs each) | 9.1 / 9.3 ms | 3.9 / 3.7 ms | ~2.4x faster |
| Server time, scan step | ~7.5 ms | ~1.7 ms | ~4.4x faster |
| Rows read | 3,857 | 3,857 | same (same result) |

Client-side wall time (30 runs, median) was 53.6 ms before and 47.7 ms after. It is dominated by the
~45 ms network round trip from a laptop to RDS, so server-side `EXPLAIN ANALYZE` is the right measure.
The gain is modest because the table is small (58k rows); it grows with table size, since each new daily
WARN load adds rows. Trade-off: one more index slows inserts slightly and uses extra storage (acceptable here).
