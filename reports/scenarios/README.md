# Failure scenarios

| Scenario | What happens | Status | Rounds | Verdicts |
|---|---|---|---|---|
| [01_happy_path](01_happy_path.md) | No failures: plan, five workers in parallel, judge accepts everything. | complete | 1 | accepted: 5 |
| [02_worker_crash_retried](02_worker_crash_retried.md) | A worker crashes once; the retry succeeds. | complete | 1 | accepted: 5 |
| [03_worker_down_fallback](03_worker_down_fallback.md) | The DuckDB agent is down for one analysis; after 3 tries the worker falls back to pandas. | complete | 1 | accepted: 5 |
| [04_worker_timeout](04_worker_timeout.md) | A worker hangs; each try times out, then the fallback answers. | complete | 1 | accepted: 5 |
| [05_silent_wrong_answer](05_silent_wrong_answer.md) | A worker returns numbers 3% too high without any error. The judge recomputes, rejects it, and the planner sends it back out to a different agent. | complete | 2 | accepted: 5 |
| [06_naive_publishes_wrong_answer](06_naive_publishes_wrong_answer.md) | Same wrong answer, naive pipeline (no judge): the wrong numbers are published. | complete | 1 | accepted_unchecked: 5 |
| [07_both_engines_fail](07_both_engines_fail.md) | Both agents fail for one analysis; the report marks it as a gap and the rest still ships. | partial | 3 | accepted: 4, missing: 1 |
| [08_judge_fails](08_judge_fails.md) | The judge itself crashes on one result: it is marked unverified, never accepted. | partial | 3 | unverified: 1, accepted: 4 |
| [09_llm_planner_garbage](09_llm_planner_garbage.md) | The LLM planner replies with text that is not a plan; the rule-based planner takes over. | complete | 1 | accepted: 5 |
| [10_llm_narrator_hallucinates](10_llm_narrator_hallucinates.md) | The LLM writes a summary with a number not in any verified result; it is rejected and the template summary is used. | complete | 1 | accepted: 5 |
| [11_agent_outage_breaker](11_agent_outage_breaker.md) | The DuckDB agent is down for everything. After 3 failures the circuit breaker skips it. | complete | 1 | accepted: 5 |
