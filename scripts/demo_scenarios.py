"""Run one scenario per failure type and save each report to reports/scenarios/."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mapipe.faults import FaultPlan  # noqa: E402
from mapipe.graph import Config, Pipeline  # noqa: E402
from mapipe.llm import ScriptedModel  # noqa: E402

Q = "Which regions and categories drive revenue, and where are returns high?"
SCENARIOS = [
    ("01_happy_path", "No failures: plan, five workers in parallel, judge accepts everything.", [], {}),
    ("02_worker_crash_retried", "A worker crashes once; the retry succeeds.", ["duckdb:crash:revenue_by_region@1"], {}),
    ("03_worker_down_fallback", "The DuckDB agent is down for one analysis; after 3 tries the worker falls back to pandas.",
     ["duckdb:crash:monthly_revenue"], {}),
    ("04_worker_timeout", "A worker hangs; each try times out, then the fallback answers.", ["duckdb:hang:return_rate_by_channel"], {}),
    ("05_silent_wrong_answer", "A worker returns numbers 3% too high without any error. The judge recomputes, rejects it, "
     "and the planner sends it back out to a different agent.", ["duckdb:corrupt:top_categories@1"], {}),
    ("06_naive_publishes_wrong_answer", "Same wrong answer, naive pipeline (no judge): the wrong numbers are published.",
     ["duckdb:corrupt:top_categories"], {"naive": True}),
    ("07_both_engines_fail", "Both agents fail for one analysis; the report marks it as a gap and the rest still ships.",
     ["duckdb:crash:return_rate_by_channel", "pandas:crash:return_rate_by_channel"], {}),
    ("08_judge_fails", "The judge itself crashes on one result: it is marked unverified, never accepted.",
     ["judge:crash:revenue_by_region"], {}),
    ("09_llm_planner_garbage", "The LLM planner replies with text that is not a plan; the rule-based planner takes over.",
     ["planner:garbage"], {"planner": '{"subtasks":[{"analysis":"aov_by_channel"}]}'}),
    ("10_llm_narrator_hallucinates", "The LLM writes a summary with a number not in any verified result; it is rejected "
     "and the template summary is used.", [], {"narrator": "Ireland made 9,999,999.99 in net revenue last year."}),
    ("11_agent_outage_breaker", "The DuckDB agent is down for everything. After 3 failures the circuit breaker skips it.",
     ["duckdb:crash"], {}),
]


def main():
    df = pd.read_csv(ROOT / "data" / "orders.csv")
    out = ROOT / "reports" / "scenarios"
    out.mkdir(parents=True, exist_ok=True)
    index = ["# Failure scenarios", "", "| Scenario | What happens | Status | Rounds | Verdicts |", "|---|---|---|---|---|"]
    for name, desc, faults, opts in SCENARIOS:
        cfg = Config.naive() if opts.get("naive") else Config()
        planner = ScriptedModel([opts["planner"]], "demo-llm") if "planner" in opts else None
        narrator = ScriptedModel([opts["narrator"]], "demo-llm") if "narrator" in opts else None
        s = Pipeline(df, cfg, FaultPlan.from_specs(faults), planner, narrator).run(Q)
        (out / f"{name}.md").write_text(f"> **Scenario:** {desc}\n>\n> **Injected faults:** `{faults or 'none'}`\n\n" + s["report"], encoding="utf-8")
        with open(out / f"{name}.trace.jsonl", "w", encoding="utf-8") as f:
            for e in s["events"]:
                f.write(json.dumps({k: v for k, v in e.items() if k != "t"}, default=str) + "\n")
        counts = {}
        for v in s["verdicts"].values():
            counts[v["verdict"]] = counts.get(v["verdict"], 0) + 1
        index.append(f"| [{name}]({name}.md) | {desc} | {s['status']} | {s['round'] + 1} | {', '.join(f'{k}: {n}' for k, n in counts.items())} |")
        print(name, s["status"], counts)
    (out / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
