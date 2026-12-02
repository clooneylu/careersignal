"""GOLD -> Neo4j: occupation-skill graph from O*NET, used by the app's "related occupations" panel.

Graph:  (:Occupation {soc, title, ai_usage_pct, major_group}) -[:REQUIRES {importance, level}]-> (:Skill {name})
Only skills rated important for the occupation (O*NET importance >= MIN_IMPORTANCE on a 1-5 scale) become edges,
so two occupations are "adjacent" when they share many important skills. Idempotent (MERGE), safe to re-run.
Occupation nodes come from MySQL dim_occupation so SOC codes match the relational side.
"""
import os
import zipfile

import pandas as pd
from neo4j import GraphDatabase
from sqlalchemy import text

from common import get_engine, latest_bronze, norm_soc

MIN_IMPORTANCE = float(os.getenv("GRAPH_MIN_IMPORTANCE", "3.5"))
SKILL_FILES = ["Essential Skills.txt", "Transferable Skills.txt"]


def read_skills():
    z = latest_bronze("onet", "*.zip")
    frames = []
    with zipfile.ZipFile(z) as zf:
        for fname in SKILL_FILES:
            name = next(n for n in zf.namelist() if n.endswith(fname))
            df = pd.read_csv(zf.open(name), sep="\t", dtype={"O*NET-SOC Code": str},
                             usecols=["O*NET-SOC Code", "Element Name", "Scale ID", "Data Value"])
            frames.append(df)
    df = pd.concat(frames)
    df["soc"] = df["O*NET-SOC Code"].map(norm_soc)
    wide = (df.pivot_table(index=["soc", "Element Name"], columns="Scale ID", values="Data Value", aggfunc="mean")
              .reset_index().rename(columns={"Element Name": "skill", "IM": "importance", "LV": "level"}))
    return wide.dropna(subset=["importance", "level"])


def main():
    with get_engine().connect() as conn:
        occ = pd.read_sql(text("SELECT soc_code AS soc, title, major_group, ai_usage_share "
                               "FROM dim_occupation WHERE is_current"), conn)
    sk = read_skills()
    sk = sk[sk["soc"].isin(occ["soc"]) & (sk["importance"] >= MIN_IMPORTANCE)]

    drv = GraphDatabase.driver(os.environ["NEO4J_URI"], auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))
    with drv.session() as s:
        s.run("CREATE CONSTRAINT occ_soc IF NOT EXISTS FOR (o:Occupation) REQUIRE o.soc IS UNIQUE")
        s.run("CREATE CONSTRAINT skill_name IF NOT EXISTS FOR (k:Skill) REQUIRE k.name IS UNIQUE")
        occ_rows = [{"soc": r.soc, "title": r.title, "mg": r.major_group,
                     "ai": None if pd.isna(r.ai_usage_share) else float(r.ai_usage_share)}
                    for r in occ.itertuples()]
        s.run("UNWIND $rows AS r MERGE (o:Occupation {soc: r.soc}) "
              "SET o.title = r.title, o.major_group = r.mg, o.ai_usage_pct = r.ai", rows=occ_rows)
        edges = [{"soc": r.soc, "skill": r.skill, "im": round(float(r.importance), 2), "lv": round(float(r.level), 2)}
                 for r in sk.itertuples()]
        for i in range(0, len(edges), 5000):
            s.run("UNWIND $rows AS r MATCH (o:Occupation {soc: r.soc}) MERGE (k:Skill {name: r.skill}) "
                  "MERGE (o)-[e:REQUIRES]->(k) SET e.importance = r.im, e.level = r.lv", rows=edges[i:i + 5000])
        n = s.run("MATCH (o:Occupation) WITH count(o) AS occ "
                  "MATCH (k:Skill) WITH occ, count(k) AS skills "
                  "MATCH ()-[e:REQUIRES]->() RETURN occ, skills, count(e) AS edges").single()
    drv.close()
    print(f"neo4j: {n['occ']} occupations, {n['skills']} skills, {n['edges']} REQUIRES edges "
          f"(importance >= {MIN_IMPORTANCE})")


if __name__ == "__main__":
    main()
