"""Fault-injection study: naive pipeline vs. the resilient one.

For each failure rate, every worker call fails with that probability (crash,
hang, silently wrong answer or empty answer, chosen at random). Each setting is
run over many seeds. We count, per subtask:
  correct  the published number matches the fault-free answer
  wrong    a number was published but it is wrong (the dangerous case)
  missing  nothing was published and the gap was reported
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mapipe.analyses import ANALYSES  # noqa: E402
from mapipe.executors import EXECUTORS  # noqa: E402
from mapipe.faults import FaultPlan  # noqa: E402
from mapipe.graph import Config, Pipeline  # noqa: E402

Q = "Give me the full picture: revenue by region, month and category, returns by channel and discount, order value by channel."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=40)
    ap.add_argument("--rates", default="0,0.1,0.2,0.3,0.5")
    a = ap.parse_args()
    df = pd.read_csv(ROOT / "data" / "orders.csv")
    truth = {n: EXECUTORS["pandas"].run(an, df) for n, an in ANALYSES.items()}
    rows = []
    for rate in [float(x) for x in a.rates.split(",")]:
        modes = {
            "naive": Config.naive(),  # one try, one engine, no judge
            "retry_no_judge": Config(judge=False, max_rounds=0),  # retries + fallback, but nothing checks answers
            "resilient": Config(),  # everything on
        }
        for mode, base in modes.items():
            for seed in range(a.seeds):
                cfg = Config(**{**base.__dict__, "timeout_s": 0.4, "backoff_base": 0.005})
                faults = FaultPlan(random_rate=rate, seed=seed)
                s = Pipeline(df, cfg, faults).run(Q)
                latest = {}
                for r in s["results"]:
                    if r["id"] not in latest or r["round"] >= latest[r["id"]]["round"]:
                        latest[r["id"]] = r
                for st in s["subtasks"]:
                    v = s["verdicts"][st["id"]]["verdict"]
                    if v in ("accepted", "accepted_unchecked"):
                        got = pd.DataFrame(latest[st["id"]]["data"])
                        ok = got.round(4).equals(truth[st["analysis"]].round(4))
                        outcome = "correct" if ok else "wrong"
                    else:
                        outcome = "missing"
                    rows.append({"rate": rate, "mode": mode, "seed": seed, "analysis": st["analysis"], "outcome": outcome})
                rows.append({"rate": rate, "mode": mode, "seed": seed, "analysis": "_run", "outcome": s["status"], "elapsed": s["elapsed_s"], "rounds": s["round"] + 1})
        print(f"rate {rate} done", flush=True)
    res = pd.DataFrame(rows)
    sub = res[res["analysis"] != "_run"]
    runs = res[res["analysis"] == "_run"]
    tab = (
        sub.groupby(["rate", "mode"])["outcome"].value_counts(normalize=True).unstack(fill_value=0).mul(100).round(1)
        .reindex(columns=["correct", "wrong", "missing"], fill_value=0)
    )
    tab["complete_runs_%"] = runs.groupby(["rate", "mode"])["outcome"].apply(lambda s: (s == "complete").mean() * 100).round(1)
    tab["median_s"] = runs.groupby(["rate", "mode"])["elapsed"].median().round(2)
    tab["mean_rounds"] = runs.groupby(["rate", "mode"])["rounds"].mean().round(2)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    tab.to_csv(out / "fault_study.csv")
    (out / "fault_study.json").write_text(json.dumps({"seeds": a.seeds, "subtasks_per_run": len(ANALYSES), "table": tab.reset_index().to_dict("records")}, indent=1))
    print(tab.to_string())


if __name__ == "__main__":
    main()
