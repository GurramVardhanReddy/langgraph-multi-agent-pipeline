> **Scenario:** The judge itself crashes on one result: it is marked unverified, never accepted.
>
> **Injected faults:** `['judge:crash:revenue_by_region']`

# Which regions and categories drive revenue, and where are returns high?

**Status:** partial  ·  **Planner:** rules  ·  **Rounds:** 3  ·  **Narrative:** template  ·  **Time:** 0.186s

## Summary

The strongest month is 2025-12 (342,908.74). Electronics is the largest category with 49.79% of net revenue. The marketplace channel has the highest return rate (11.76%). Return rate rises from 5.96% with no discount to 12.09% at the deepest discount.

## t1 · revenue_by_region — unverified

_agent: duckdb · attempts: 1 · round: 2_

_Not reported: this result could not be verified._

## t2 · monthly_revenue — accepted

_agent: duckdb · attempts: 1 · round: 0 · checked against: pandas_

| month | net_revenue | mom_growth_pct |
|---|---|---|
| 2025-01 | 284,176.04 |  |
| 2025-02 | 265,683.85 | -6.51 |
| 2025-03 | 285,353.69 | 7.40 |
| 2025-04 | 270,685.75 | -5.14 |
| 2025-05 | 306,974.54 | 13.41 |
| 2025-06 | 264,099.08 | -13.97 |
| 2025-07 | 277,074.29 | 4.91 |
| 2025-08 | 288,348.93 | 4.07 |
| 2025-09 | 290,196.80 | 0.64 |
| 2025-10 | 285,182.85 | -1.73 |
| 2025-11 | 338,472.66 | 18.69 |
| 2025-12 | 342,908.74 | 1.31 |

## t3 · top_categories — accepted

_agent: duckdb · attempts: 1 · round: 0 · checked against: pandas_

| category | net_revenue | share_pct |
|---|---|---|
| books | 140,517.65 | 4.02 |
| electronics | 1,742,333.27 | 49.79 |
| fashion | 398,097.79 | 11.38 |
| home | 658,768.18 | 18.83 |
| sports | 559,440.32 | 15.99 |

## t4 · return_rate_by_channel — accepted

_agent: duckdb · attempts: 1 · round: 0 · checked against: pandas_

| channel | orders | return_rate_pct |
|---|---|---|
| app | 6,942.00 | 6.89 |
| marketplace | 3,011.00 | 11.76 |
| web | 10,047.00 | 6.74 |

## t5 · discount_return_rate — accepted

_agent: duckdb · attempts: 1 · round: 0 · checked against: pandas_

| discount | orders | return_rate_pct |
|---|---|---|
| 0.00 | 9,992.00 | 5.96 |
| 0.05 | 4,063.00 | 6.92 |
| 0.10 | 3,063.00 | 8.95 |
| 0.20 | 1,914.00 | 12.59 |
| 0.30 | 968.00 | 12.09 |

## Gaps

- **revenue_by_region**: unverified — judge failed: judge crashed while recomputing

## What went wrong and how it was handled

- `judge` **judge_failed** {"subtask": "t1", "error": "judge crashed while recomputing", "action": "treat as unverified, never as accepted"}
- `replan` **replan** {"round": 1, "subtasks": ["t1"], "avoid": {"t1": []}}
- `judge` **judge_failed** {"subtask": "t1", "error": "judge crashed while recomputing", "action": "treat as unverified, never as accepted"}
- `replan` **replan** {"round": 2, "subtasks": ["t1"], "avoid": {"t1": []}}
- `judge` **judge_failed** {"subtask": "t1", "error": "judge crashed while recomputing", "action": "treat as unverified, never as accepted"}
