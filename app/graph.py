"""Neo4j access for the "career moves" panel. Access pattern: multi-hop traversal
occupation -> shared skills -> other occupations, which would be a costly self-join in SQL."""
import os

import pandas as pd
import streamlit as st
from neo4j import GraphDatabase


def configured() -> bool:
    return bool(os.getenv("NEO4J_URI"))


@st.cache_resource
def driver():
    return GraphDatabase.driver(os.environ["NEO4J_URI"],
                                auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]))


@st.cache_data(ttl=300, show_spinner=False)
def run(cypher: str, params: tuple = ()) -> pd.DataFrame:
    with driver().session() as s:
        return pd.DataFrame([dict(r) for r in s.run(cypher, dict(params))])


ADJACENT = """
MATCH (o:Occupation {soc:$soc})-[:REQUIRES]->(k:Skill)<-[:REQUIRES]-(o2:Occupation)
WHERE o2 <> o
WITH o, o2, collect(k.name) AS shared
WITH o, o2, shared, size(shared) AS n_shared,
     COUNT { (o)-[:REQUIRES]->() } AS deg_o, COUNT { (o2)-[:REQUIRES]->() } AS deg_o2
RETURN o2.soc AS soc, o2.title AS title, o2.ai_usage_pct AS ai_usage_pct,
       n_shared AS shared_skills, round(1.0 * n_shared / (deg_o + deg_o2 - n_shared), 2) AS skill_overlap,
       shared AS shared_skill_names
ORDER BY skill_overlap DESC, n_shared DESC
LIMIT $limit
"""
