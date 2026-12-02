"""CareerSignal: where AI is reshaping jobs, and where layoffs and hiring are moving.
All figures are correlations from public data; nothing here shows that AI caused a layoff."""
import altair as alt
import pandas as pd
import streamlit as st

import graph
from db import months_back, query

st.set_page_config(page_title="CareerSignal", page_icon="📡", layout="wide")

st.title("CareerSignal")
st.caption("Where AI is reshaping jobs, and where layoffs and hiring are moving. "
           "**Correlations only: no source says a layoff was caused by AI.**")

# ---------------------------------------------------------------- sidebar: time window
latest = int(query("SELECT MAX(date_key) AS k FROM fact_posting_index_state")["k"][0])
end = st.sidebar.number_input("Window ends (YYYYMM)", value=latest, min_value=202001, max_value=latest, step=1)
start = months_back(int(end), 11)
base = st.sidebar.number_input("Compare postings to (YYYYMM)", value=months_back(int(end), 48),
                               min_value=202001, max_value=int(end), step=1)
st.sidebar.markdown(f"Layoff window: **{start} to {int(end)}** (12 months)")
st.sidebar.markdown("Indeed index: 100 = 1 Feb 2020. Percent change compares the window's last month "
                    "with the comparison month.")
P = (("start", start), ("end", int(end)), ("base", int(base)))

tab_over, tab_occ, tab_exp, tab_state, tab_ind, tab_moves, tab_data = st.tabs(
    ["Overview", "AI usage by occupation", "Exposure vs postings", "Layoffs by state",
     "Industries", "Career moves", "Data and sources"])

# ---------------------------------------------------------------- overview
with tab_over:
    k = query("""SELECT SUM(employees_affected) AS emp, COUNT(*) AS notices, COUNT(DISTINCT state_key) AS states
                 FROM fact_layoff WHERE date_key BETWEEN :start AND :end""", P).iloc[0]
    idx = query("""SELECT ROUND(AVG(total_index),1) AS v FROM fact_posting_index_state
                   WHERE date_key = :end""", P).iloc[0]["v"]
    top = query("""SELECT title, ROUND(ai_usage_share,2) AS pct FROM dim_occupation
                   WHERE is_current ORDER BY ai_usage_share DESC LIMIT 1""").iloc[0]
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Employees in WARN notices (12 mo)", f"{int(k.emp or 0):,}")
    c2.metric("WARN notices", f"{int(k.notices):,}")
    c3.metric("Avg state postings index", idx, help="Indeed Hiring Lab, 100 = Feb 2020")
    c4.metric("Most AI-used occupation", top.title, f"{top.pct}% of usage")

    monthly = query("""SELECT d.month_start AS month, SUM(l.employees_affected) AS employees
                       FROM fact_layoff l JOIN dim_date d ON d.date_key = l.date_key
                       WHERE l.date_key BETWEEN :b AND :end GROUP BY d.month_start ORDER BY d.month_start""",
                    (("b", months_back(int(end), 35)), ("end", int(end))))
    st.subheader("WARN layoff notices by month (employees affected)")
    st.altair_chart(alt.Chart(monthly).mark_area(opacity=0.6, line=True).encode(
        x=alt.X("month:T", title=None), y=alt.Y("employees:Q", title="Employees affected"),
        tooltip=["month:T", "employees:Q"]).properties(height=260), use_container_width=True)
    st.info("WARN notices are advance notices of planned layoffs and are dated by notice or effective date, "
            "so recent months can be incomplete. Months that mix both can look uneven.")

# ---------------------------------------------------------------- Q1
with tab_occ:
    st.subheader("Which occupations use AI the most, and how did postings in their sector move?")
    df = query("""
        SELECT RANK() OVER (ORDER BY o.ai_usage_share DESC) AS ai_rank, o.soc_code, o.title,
               ROUND(o.ai_usage_share, 2) AS ai_usage_pct, s.sector_name,
               ROUND(100 * (cur.total_index / base.total_index - 1), 1) AS sector_postings_change_pct
        FROM dim_occupation o
        JOIN map_soc_sector m ON m.soc_code = o.soc_code
        JOIN dim_sector s ON s.sector_key = m.sector_key
        JOIN fact_posting_index_sector cur  ON cur.sector_key = s.sector_key  AND cur.date_key  = :end
        JOIN fact_posting_index_sector base ON base.sector_key = s.sector_key AND base.date_key = :base
        WHERE o.is_current ORDER BY ai_rank LIMIT 40""", P)
    n = st.slider("Occupations shown", 5, 40, 15)
    d = df.head(n)
    st.altair_chart(alt.Chart(d).mark_bar().encode(
        y=alt.Y("title:N", sort="-x", title=None), x=alt.X("ai_usage_pct:Q", title="Share of Claude usage (%)"),
        color=alt.Color("sector_postings_change_pct:Q", title="Sector postings change %",
                        scale=alt.Scale(scheme="redblue", domainMid=0)),
        tooltip=["title", "ai_usage_pct", "sector_name", "sector_postings_change_pct"]).properties(
        height=24 * n + 40), use_container_width=True)
    st.dataframe(d, width="stretch", hide_index=True)
    st.caption("Occupation-to-sector mapping is a heuristic (SOC code prefix to Indeed sector). "
               "AI usage share is the occupation's share of Claude conversations in the Anthropic Economic Index.")

# ---------------------------------------------------------------- Q2
with tab_exp:
    st.subheader("Do sectors with higher AI exposure show weaker posting trends?")
    sec = query("""
        WITH sector_exposure AS (
            SELECT s.sector_key, s.sector_name, AVG(o.ai_usage_share) AS avg_ai_pct, COUNT(*) AS n_occ
            FROM dim_sector s JOIN map_soc_sector m ON m.sector_key = s.sector_key
            JOIN dim_occupation o ON o.soc_code = m.soc_code AND o.is_current
            GROUP BY s.sector_key, s.sector_name HAVING COUNT(*) >= 5)
        SELECT e.sector_name, e.n_occ, e.avg_ai_pct,
               100 * (cur.total_index / base.total_index - 1) AS postings_change_pct,
               NTILE(4) OVER (ORDER BY e.avg_ai_pct) AS exposure_group
        FROM sector_exposure e
        JOIN fact_posting_index_sector cur  ON cur.sector_key = e.sector_key  AND cur.date_key  = :end
        JOIN fact_posting_index_sector base ON base.sector_key = e.sector_key AND base.date_key = :base""", P)
    st.altair_chart(alt.Chart(sec).mark_circle(size=140).encode(
        x=alt.X("avg_ai_pct:Q", title="Average AI usage share of the sector's occupations (%)"),
        y=alt.Y("postings_change_pct:Q", title="Postings change vs comparison month (%)"),
        color=alt.Color("exposure_group:O", title="Exposure quartile"),
        tooltip=["sector_name", "n_occ", "avg_ai_pct", "postings_change_pct"]).properties(height=380),
        use_container_width=True)
    grp = sec.groupby("exposure_group").agg(sectors=("sector_name", "count"),
                                            avg_ai_pct=("avg_ai_pct", "mean"),
                                            avg_postings_change_pct=("postings_change_pct", "mean")).round(2)
    st.dataframe(grp, width="stretch")
    if len(sec) >= 4:
        r = sec["avg_ai_pct"].corr(sec["postings_change_pct"])
        st.metric("Correlation across sectors", f"{r:.2f}",
                  help=f"Pearson r over {len(sec)} sectors. A correlation, not a cause.")
    st.caption("Only sectors with 5 or more mapped occupations are used. Indeed has no entry-level split, "
               "so this compares overall postings. With so few sectors, treat this as a pattern to explore, not a finding.")

# ---------------------------------------------------------------- Q3
with tab_state:
    st.subheader("Layoffs by state vs. each state's postings trend")
    st_df = query("""
        WITH l AS (SELECT state_key, SUM(employees_affected) AS employees, COUNT(*) AS notices
                   FROM fact_layoff WHERE date_key BETWEEN :start AND :end GROUP BY state_key)
        SELECT RANK() OVER (ORDER BY l.employees DESC) AS layoff_rank, st.state_abbr, st.state_name,
               l.employees, l.notices, ROUND(cur.total_index, 1) AS postings_index_now,
               ROUND(100 * (cur.total_index / base.total_index - 1), 1) AS postings_change_pct
        FROM l JOIN dim_state st ON st.state_key = l.state_key
        JOIN fact_posting_index_state cur  ON cur.state_key  = l.state_key AND cur.date_key  = :end
        JOIN fact_posting_index_state base ON base.state_key = l.state_key AND base.date_key = :base
        ORDER BY layoff_rank""", P)
    left, right = st.columns(2)
    with left:
        st.altair_chart(alt.Chart(st_df.head(15)).mark_bar().encode(
            y=alt.Y("state_abbr:N", sort="-x", title=None), x=alt.X("employees:Q", title="Employees affected"),
            tooltip=["state_name", "employees", "notices"]).properties(height=400, title="Top 15 states"),
            use_container_width=True)
    with right:
        st.altair_chart(alt.Chart(st_df).mark_circle(size=90).encode(
            x=alt.X("employees:Q", scale=alt.Scale(type="log"), title="Employees affected (log scale)"),
            y=alt.Y("postings_change_pct:Q", title="Postings change (%)"),
            tooltip=["state_name", "employees", "postings_change_pct"]).properties(
            height=400, title="Layoffs vs postings trend"), use_container_width=True)
    st.dataframe(st_df.drop(columns=["layoff_rank"]), width="stretch", hide_index=True)
    st.caption("Counts are employees named in WARN notices, not per capita: large states rank high on size alone. "
               "Some notices are advance notices of layoffs that may not happen.")

# ---------------------------------------------------------------- Q4
with tab_ind:
    st.subheader("Industry layoffs: official BLS JOLTS vs WARN notices")
    ind = query("""
        SELECT i.sector_name, SUM(j.layoffs_discharges) AS jolts_layoffs_thousands,
               SUM(j.job_openings) AS jolts_openings_thousands,
               ROUND(SUM(j.layoffs_discharges) / SUM(j.job_openings), 3) AS layoffs_per_opening,
               w.warn_employees, w.warn_notices
        FROM dim_industry i
        JOIN fact_jolts j ON j.industry_key = i.industry_key AND j.date_key BETWEEN :start AND :end
        LEFT JOIN (SELECT industry_key, SUM(employees_affected) AS warn_employees, COUNT(*) AS warn_notices
                   FROM fact_layoff WHERE date_key BETWEEN :start AND :end AND industry_key IS NOT NULL
                   GROUP BY industry_key) w ON w.industry_key = i.industry_key
        GROUP BY i.industry_key, i.sector_name, w.warn_employees, w.warn_notices
        ORDER BY layoffs_per_opening DESC""", P)
    st.altair_chart(alt.Chart(ind).mark_bar().encode(
        y=alt.Y("sector_name:N", sort="-x", title=None),
        x=alt.X("layoffs_per_opening:Q", title="JOLTS layoffs per job opening"),
        tooltip=list(ind.columns)).properties(height=360), use_container_width=True)
    st.dataframe(ind, width="stretch", hide_index=True)
    st.caption("JOLTS is national and in thousands. Only about a third of WARN employers could be matched to an "
               "industry (keyword guess), so the WARN columns are directional and undercount.")

# ---------------------------------------------------------------- Neo4j: career moves
with tab_moves:
    st.subheader("Career moves: occupations that share your skills")
    if not graph.configured():
        st.warning("Graph database is not configured (NEO4J_URI is not set).")
    else:
        occs = query("SELECT soc_code, title FROM dim_occupation WHERE is_current ORDER BY title")
        pick = st.selectbox("Your current or target occupation", occs["title"],
                            index=int(occs.index[occs["title"] == "Data Scientists"][0])
                            if (occs["title"] == "Data Scientists").any() else 0)
        soc = occs.loc[occs["title"] == pick, "soc_code"].iloc[0]
        lim = st.slider("Neighbours shown", 5, 30, 12)
        try:
            adj = graph.run(graph.ADJACENT, (("soc", soc), ("limit", lim)))
        except Exception as e:  # graph down should not take the whole app down
            st.error(f"Graph query failed: {type(e).__name__}")
            adj = None
        if adj is not None and adj.empty:
            st.info("No skill data for this occupation.")
        elif adj is not None:
            adj["skills in common"] = adj["shared_skill_names"].map(lambda x: ", ".join(sorted(x)[:6]) + ("..." if len(x) > 6 else ""))
            st.altair_chart(alt.Chart(adj).mark_bar().encode(
                y=alt.Y("title:N", sort="-x", title=None),
                x=alt.X("skill_overlap:Q", title="Skill overlap (shared / combined important skills)"),
                color=alt.Color("ai_usage_pct:Q", title="AI usage %", scale=alt.Scale(scheme="blues")),
                tooltip=["title", "skill_overlap", "shared_skills", "ai_usage_pct"]).properties(
                height=24 * len(adj) + 40), use_container_width=True)
            st.dataframe(adj[["title", "skill_overlap", "shared_skills", "ai_usage_pct", "skills in common"]],
                         width="stretch", hide_index=True)
    st.caption("Graph built from O*NET importance ratings (skills rated 3.5 or higher out of 5). "
               "Overlap says two jobs ask for similar skills, not that moving between them is easy or that jobs exist.")

# ---------------------------------------------------------------- data and provenance
with tab_data:
    st.subheader("Data sources and freshness")
    st.markdown("""
| Source | Used for | License | Refresh |
|---|---|---|---|
| Anthropic Economic Index + O*NET | AI usage and occupations | See sources | Per release |
| WARN notices (Hugging Face mirror) | Layoffs | CC BY 4.0 | Daily job; mirror may lag |
| BLS JOLTS | Industry layoffs and openings | Public domain | Monthly |
| Indeed Hiring Lab | Postings index | CC BY 4.0, attribution to Indeed Hiring Lab | Daily job; published weekly |
""")
    fresh = query("""SELECT MAX(notice_date) AS newest_notice, MAX(date_key) AS newest_month, COUNT(*) AS rows_
                     FROM fact_layoff""").iloc[0]
    st.write(f"Newest WARN notice date in the database: **{fresh.newest_notice}** "
             f"({int(fresh.rows_):,} notices loaded). If this is old, the upstream mirror has stopped updating.")
    st.subheader("Data catalog")
    st.dataframe(query("""SELECT dataset_name, owner, license, refresh_policy, last_accessed, sensitivity,
                                 retention, pii_handling, source_url FROM data_catalog ORDER BY dataset_name"""),
                 width="stretch", hide_index=True)
    st.subheader("Latest pipeline runs")
    st.dataframe(query("""SELECT source_name, layer, started_at, finished_at, rows_in, rows_passed,
                                 rows_rejected, status FROM etl_run_log ORDER BY run_id DESC LIMIT 15"""),
                 width="stretch", hide_index=True)
    st.subheader("Rows rejected by data-quality rules")
    st.dataframe(query("""SELECT target_table, rule_name, COUNT(*) AS rejected_rows FROM dq_reject
                          GROUP BY target_table, rule_name ORDER BY rejected_rows DESC LIMIT 20"""),
                 width="stretch", hide_index=True)
