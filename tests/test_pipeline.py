import json

import pytest

from mapipe.analyses import ANALYSES
from mapipe.executors import EXECUTORS
from mapipe.faults import FaultPlan, FaultRule
from mapipe.graph import Config, Pipeline, grounded, parse_plan
from mapipe.llm import ScriptedModel

FAST = dict(timeout_s=0.5, backoff_base=0.0)
Q = "Which regions and categories drive revenue, and where are returns high?"


def run(df, specs=(), config=None, **kw):
    return Pipeline(df, config or Config(**FAST), FaultPlan.from_specs(list(specs)), **kw).run(Q)


def verdict(state, analysis):
    st = next(s for s in state["subtasks"] if s["analysis"] == analysis)
    return state["verdicts"][st["id"]]["verdict"]


def events(state, name):
    return [e for e in state["events"] if e["event"] == name]


@pytest.mark.parametrize("name", list(ANALYSES))
def test_engines_agree(df, name):
    a = ANALYSES[name]
    assert EXECUTORS["duckdb"].run(a, df).equals(EXECUTORS["pandas"].run(a, df))


def test_happy_path(df):
    s = run(df)
    assert s["status"] == "complete" and s["round"] == 0
    assert all(v["verdict"] == "accepted" for v in s["verdicts"].values())


def test_workers_run_in_parallel(df):
    # every worker hangs once for ~0.75s; in parallel the round takes ~1 hang, not N hangs
    specs = [f"duckdb:hang:{a}@1" for a in ANALYSES]
    s = run(df, specs)
    assert s["status"] == "complete"
    assert s["elapsed_s"] < 0.75 * len(s["subtasks"]) / 2


def test_crash_is_retried(df):
    s = run(df, ["duckdb:crash:revenue_by_region@1"])
    assert verdict(s, "revenue_by_region") == "accepted"
    assert len(events(s, "attempt_failed")) == 1 and not events(s, "fallback")


def test_persistent_failure_falls_back(df):
    s = run(df, ["duckdb:crash:monthly_revenue"])
    assert verdict(s, "monthly_revenue") == "accepted"
    assert events(s, "fallback")[0]["to_agent"] == "pandas"


def test_timeout_is_a_failure(df):
    s = run(df, ["duckdb:hang:top_categories"])
    assert any(e["kind"] == "timeout" for e in events(s, "attempt_failed"))
    assert verdict(s, "top_categories") == "accepted"


def test_judge_catches_silent_corruption_and_replans(df):
    s = run(df, ["duckdb:corrupt:top_categories@1"])
    assert events(s, "rejected")
    rp = events(s, "replan")[0]
    assert rp["avoid"] == {next(x["id"] for x in s["subtasks"] if x["analysis"] == "top_categories"): ["duckdb"]}
    assert verdict(s, "top_categories") == "accepted" and s["round"] == 1


def test_naive_pipeline_reports_corrupted_numbers(df):
    s = run(df, ["duckdb:corrupt:top_categories"], config=Config.naive())
    assert verdict(s, "top_categories") == "accepted_unchecked"  # the wrong number is published


def test_everything_fails_degrades_gracefully(df):
    s = run(df, ["duckdb:crash:return_rate_by_channel", "pandas:crash:return_rate_by_channel"])
    assert s["status"] == "partial"
    assert verdict(s, "return_rate_by_channel") == "missing"
    assert "## Gaps" in s["report"] and "return_rate_by_channel" in s["report"]


def test_judge_failure_never_becomes_accepted(df):
    s = run(df, ["judge:crash:revenue_by_region"])
    assert verdict(s, "revenue_by_region") == "unverified"
    assert s["status"] == "partial"


def test_circuit_breaker_skips_failing_agent(df):
    cfg = Config(**FAST, breaker_threshold=2)
    s = run(df, ["duckdb:crash"], config=cfg)  # duckdb is down for everything
    assert s["status"] == "complete"
    assert all(r["agent"] == "pandas" for r in s["results"])


def test_llm_planner_used_when_valid(df):
    llm = ScriptedModel([json.dumps({"subtasks": [{"analysis": "aov_by_channel", "why": "x"}]})])
    s = run(df, planner_llm=llm)
    assert s["planner"] == "llm:scripted" and [t["analysis"] for t in s["subtasks"]] == ["aov_by_channel"]


@pytest.mark.parametrize("reply", ["not json at all", '{"subtasks": [{"analysis": "made_up"}]}', '{"subtasks": []}'])
def test_bad_planner_output_falls_back_to_rules(df, reply):
    s = run(df, planner_llm=ScriptedModel([reply]))
    assert s["planner"] == "rules" and events(s, "planner_failed")
    assert s["status"] == "complete"


def test_planner_garbage_fault(df):
    s = run(df, ["planner:garbage"], planner_llm=ScriptedModel(['{"subtasks":[{"analysis":"aov_by_channel"}]}']))
    assert s["planner"] == "rules"


def test_hallucinated_narrative_is_rejected(df):
    s = run(df, narrator_llm=ScriptedModel(["Ireland made 9,999,999.99 in revenue."]))
    assert s["narrator"] == "template" and events(s, "narrative_rejected")


def test_grounded_narrative_is_kept(df):
    s = run(df)
    s2 = run(df, narrator_llm=ScriptedModel([s["narrative"]]))
    assert s2["narrator"] == "llm:scripted"


def test_grounding_check():
    import pandas as pd
    acc = {"x": pd.DataFrame({"v": [12.3456, 1000.0]})}
    assert grounded("It was 12.35 and 1,000.00 in 2025-03.", acc)[0]
    assert not grounded("It was 12.40.", acc)[0]


def test_fault_spec_parsing():
    r = FaultRule.parse("duckdb:crash:monthly_revenue@1,2")
    assert (r.agent, r.kind, r.analysis, r.attempts) == ("duckdb", "crash", "monthly_revenue", (1, 2))
    with pytest.raises(ValueError):
        FaultRule.parse("duckdb:explode")


def test_parse_plan_dedupes():
    items = parse_plan('{"subtasks":[{"analysis":"aov_by_channel"},{"analysis":"aov_by_channel"}]}')
    assert len(items) == 1
