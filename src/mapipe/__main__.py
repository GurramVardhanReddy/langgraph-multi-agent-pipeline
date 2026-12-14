"""Command line: python -m mapipe "question" [--fault duckdb:crash@1] [--naive] [--llm]."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from .faults import FaultPlan
from .graph import Config, Pipeline
from .llm import from_env

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Planner, parallel workers and a judge (LangGraph)")
    ap.add_argument("question")
    ap.add_argument("--data", default=str(ROOT / "data" / "orders.csv"))
    ap.add_argument("--fault", action="append", default=[], help="agent:kind[:analysis][@attempts], repeatable")
    ap.add_argument("--random-rate", type=float, default=0.0, help="probability that any worker call fails")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--naive", action="store_true", help="no retries, no fallback, no judge (baseline)")
    ap.add_argument("--llm", action="store_true", help="use LLM_MODEL / LLM_BASE_URL / LLM_API_KEY for planner and narrator")
    ap.add_argument("--out", help="write the markdown report here")
    ap.add_argument("--trace", help="write the event trace (JSON lines) here")
    a = ap.parse_args(argv)

    faults = FaultPlan.from_specs(a.fault)
    faults.random_rate, faults.seed = a.random_rate, a.seed
    faults.__post_init__()
    llm = from_env() if a.llm else None
    pipe = Pipeline(pd.read_csv(a.data), Config.naive() if a.naive else Config(), faults, llm, llm)
    state = pipe.run(a.question)
    print(state["report"])
    if a.out:
        Path(a.out).write_text(state["report"], encoding="utf-8")
    if a.trace:
        with open(a.trace, "w", encoding="utf-8") as f:
            for e in state["events"]:
                f.write(json.dumps(e, default=str) + "\n")
    return 0 if state["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
