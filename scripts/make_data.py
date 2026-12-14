"""Generate the synthetic orders dataset used by the demos and tests.

The data is synthetic and seeded, so every run of the pipeline and the
fault-injection study is reproducible. It is labelled as synthetic in the README.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parents[1] / "data" / "orders.csv"


def make(n: int = 20_000, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.to_datetime("2025-01-01") + pd.to_timedelta(rng.integers(0, 365, n), unit="D")
    region = rng.choice(["Ireland", "UK", "Germany", "France", "Spain"], n, p=[0.3, 0.25, 0.2, 0.15, 0.1])
    channel = rng.choice(["web", "app", "marketplace"], n, p=[0.5, 0.35, 0.15])
    category = rng.choice(["electronics", "home", "fashion", "sports", "books"], n)
    base = {"electronics": 180, "home": 70, "fashion": 45, "sports": 60, "books": 15}
    unit_price = np.array([base[c] for c in category]) * rng.lognormal(0, 0.25, n)
    units = rng.integers(1, 5, n)
    discount = np.round(rng.choice([0, 0.05, 0.1, 0.2, 0.3], n, p=[0.5, 0.2, 0.15, 0.1, 0.05]), 2)
    # seasonality: more orders in Q4 is simulated through a higher unit count
    month = dates.month.to_numpy()
    units = units + (month >= 11) * rng.integers(0, 2, n)
    p_return = 0.04 + 0.25 * discount + (channel == "marketplace") * 0.05 + (category == "fashion") * 0.06
    returned = rng.random(n) < p_return
    return pd.DataFrame(
        {
            "order_id": np.arange(1, n + 1),
            "order_date": dates.strftime("%Y-%m-%d"),
            "region": region,
            "channel": channel,
            "category": category,
            "units": units,
            "unit_price": np.round(unit_price, 2),
            "discount": discount,
            "returned": returned.astype(int),
        }
    ).sort_values("order_date", kind="stable")


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    df = make()
    df.to_csv(OUT, index=False, lineterminator="\n")
    print(f"wrote {len(df):,} rows to {OUT}")
