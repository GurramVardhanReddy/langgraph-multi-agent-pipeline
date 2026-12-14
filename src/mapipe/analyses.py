"""The analyses the planner can choose from.

Each analysis has two independent implementations: a DuckDB SQL query and a
pandas function. Workers run one of them; the judge recomputes the result with
the other, so a wrong number cannot pass just because the same code produced it
twice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import pandas as pd

NET = "units * unit_price * (1 - discount) * (1 - returned)"


def _net(df: pd.DataFrame) -> pd.Series:
    return df["units"] * df["unit_price"] * (1 - df["discount"]) * (1 - df["returned"])


@dataclass(frozen=True)
class Analysis:
    name: str
    description: str
    keywords: tuple[str, ...]
    sql: str
    pandas_fn: Callable[[pd.DataFrame], pd.DataFrame]
    key: str  # column that identifies a row, used to align results
    checks: tuple[str, ...] = field(default_factory=tuple)


def _revenue_by_region(df):
    g = df.assign(net=_net(df)).groupby("region")
    return pd.DataFrame({"net_revenue": g["net"].sum(), "orders": g.size()}).reset_index()


def _monthly_revenue(df):
    m = df.assign(net=_net(df), month=df["order_date"].str[:7]).groupby("month")["net"].sum().reset_index()
    m = m.rename(columns={"net": "net_revenue"})
    m["mom_growth_pct"] = m["net_revenue"].pct_change() * 100
    return m


def _top_categories(df):
    c = df.assign(net=_net(df)).groupby("category")["net"].sum().reset_index(name="net_revenue")
    c["share_pct"] = c["net_revenue"] / c["net_revenue"].sum() * 100
    return c


def _return_rate_by_channel(df):
    g = df.groupby("channel")
    return pd.DataFrame({"orders": g.size(), "return_rate_pct": g["returned"].mean() * 100}).reset_index()


def _discount_return_rate(df):
    g = df.groupby("discount")
    return pd.DataFrame({"orders": g.size(), "return_rate_pct": g["returned"].mean() * 100}).reset_index()


def _aov_by_channel(df):
    g = df.assign(net=_net(df)).groupby("channel")["net"].mean().reset_index(name="avg_order_value")
    return g


ANALYSES: dict[str, Analysis] = {
    a.name: a
    for a in [
        Analysis(
            "revenue_by_region",
            "Net revenue (after discounts and returns) and order count per region",
            ("region", "country", "market", "where", "revenue"),
            f"SELECT region, SUM({NET}) AS net_revenue, COUNT(*) AS orders FROM orders GROUP BY region",
            _revenue_by_region,
            "region",
            ("non_negative:net_revenue",),
        ),
        Analysis(
            "monthly_revenue",
            "Net revenue per month and month-over-month growth",
            ("month", "trend", "growth", "season", "over time", "revenue"),
            f"""SELECT month, net_revenue,
                   (net_revenue / LAG(net_revenue) OVER (ORDER BY month) - 1) * 100 AS mom_growth_pct
                FROM (SELECT substr(order_date, 1, 7) AS month, SUM({NET}) AS net_revenue
                      FROM orders GROUP BY 1)""",
            _monthly_revenue,
            "month",
            ("non_negative:net_revenue", "row_count:12"),
        ),
        Analysis(
            "top_categories",
            "Net revenue and revenue share per product category",
            ("category", "categories", "product", "mix", "share"),
            f"""SELECT category, SUM({NET}) AS net_revenue,
                   SUM({NET}) * 100.0 / SUM(SUM({NET})) OVER () AS share_pct
                FROM orders GROUP BY category""",
            _top_categories,
            "category",
            ("sums_to_100:share_pct", "non_negative:net_revenue"),
        ),
        Analysis(
            "return_rate_by_channel",
            "Order count and return rate (%) per sales channel",
            ("return", "returns", "channel", "refund"),
            "SELECT channel, COUNT(*) AS orders, AVG(returned) * 100 AS return_rate_pct FROM orders GROUP BY channel",
            _return_rate_by_channel,
            "channel",
            ("percentage:return_rate_pct",),
        ),
        Analysis(
            "discount_return_rate",
            "Return rate (%) at each discount level",
            ("discount", "promotion", "return", "returns"),
            "SELECT discount, COUNT(*) AS orders, AVG(returned) * 100 AS return_rate_pct FROM orders GROUP BY discount",
            _discount_return_rate,
            "discount",
            ("percentage:return_rate_pct",),
        ),
        Analysis(
            "aov_by_channel",
            "Average net order value per sales channel",
            ("order value", "aov", "basket", "channel", "spend"),
            f"SELECT channel, AVG({NET}) AS avg_order_value FROM orders GROUP BY channel",
            _aov_by_channel,
            "channel",
            ("non_negative:avg_order_value",),
        ),
    ]
}


def normalise(df: pd.DataFrame, analysis: Analysis) -> pd.DataFrame:
    """Sort by the key and round, so results from both engines compare cleanly."""
    out = df.sort_values(analysis.key).reset_index(drop=True)
    for col in out.select_dtypes("number").columns:
        out[col] = out[col].astype(float).round(6)
    return out
