"""Read-only database access for the Streamlit app. Credentials come from environment variables only."""
import os
from urllib.parse import quote_plus

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, text


@st.cache_resource
def engine():
    # The app uses a SELECT-only account (APP_DB_USER); falls back to DB_USER for local development.
    user = os.getenv("APP_DB_USER") or os.environ["DB_USER"]
    pwd = os.getenv("APP_DB_PASSWORD") or os.environ["DB_PASSWORD"]
    url = "mysql+pymysql://{u}:{p}@{h}:{port}/{db}?charset=utf8mb4".format(
        u=user, p=quote_plus(pwd), h=os.environ["DB_HOST"],
        port=os.getenv("DB_PORT", "3306"), db=os.getenv("DB_NAME", "careersignal"))
    return create_engine(url, pool_pre_ping=True, pool_recycle=1800)


@st.cache_data(ttl=300, show_spinner=False)
def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Run a parameterised SELECT. `params` is a tuple of (name, value) pairs so it is hashable for caching."""
    with engine().connect() as conn:
        return pd.read_sql(text(sql), conn, params=dict(params))


def months_back(date_key: int, n: int) -> int:
    """date_key is YYYYMM; return the key n months earlier."""
    y, m = divmod(date_key, 100)
    idx = y * 12 + (m - 1) - n
    return (idx // 12) * 100 + idx % 12 + 1
