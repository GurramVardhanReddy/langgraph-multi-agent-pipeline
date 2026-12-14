"""Executors: the two engines a worker can use to run an analysis."""
from __future__ import annotations

import duckdb
import pandas as pd

from .analyses import Analysis, normalise


class Executor:
    name: str

    def run(self, analysis: Analysis, df: pd.DataFrame) -> pd.DataFrame:  # pragma: no cover
        raise NotImplementedError


class DuckDBExecutor(Executor):
    name = "duckdb"

    def run(self, analysis, df):
        con = duckdb.connect()
        try:
            con.register("orders", df)
            return normalise(con.execute(analysis.sql).df(), analysis)
        finally:
            con.close()


class PandasExecutor(Executor):
    name = "pandas"

    def run(self, analysis, df):
        return normalise(analysis.pandas_fn(df), analysis)


EXECUTORS: dict[str, Executor] = {"duckdb": DuckDBExecutor(), "pandas": PandasExecutor()}
PRIMARY = "duckdb"
FALLBACK = "pandas"


def other(name: str) -> str:
    return FALLBACK if name == PRIMARY else PRIMARY
