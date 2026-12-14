# Multi-agent analysis pipeline with LangGraph: planner, parallel workers, judge

A planner agent splits a business question into independent analyses. Worker agents run them **in parallel**. A judge agent **re-computes every answer independently** and rejects anything it cannot confirm, then sends the rejected work back out. The project is built to show **what happens when an agent fails**: crashes, timeouts, silently wrong answers, a broken planner, a judge that fails, and an LLM that invents a number.

```mermaid
graph LR
  Q([question]) --> P[planner]
  P -- fan-out --> W1[worker] & W2[worker] & W3[worker] & W4[worker] & W5[worker]
  W1 & W2 & W3 & W4 & W5 --> J{judge}
  J -- rejected or missing --> R[replan] -- fan-out, avoiding the agent that failed --> W1
  J -- all verified, or out of rounds --> S[synthesize] --> OUT([report with gaps marked])
```

## Headline result

Fault-injection study, 40 seeds per setting, 6 analyses per run (240 subtasks per row). Every worker call fails at the given rate with a crash, a hang, an empty answer or a **silently wrong answer** (one metric 3% off, no error raised).

| Failure rate | Pipeline | Correct | **Wrong numbers published** | Missing (reported as a gap) | Runs fully complete |
|---|---|---|---|---|---|
| 10% | naive (1 try, no judge) | 90.0% | 1.2% | 8.8% | 62.5% |
| 10% | retries + fallback, no judge | 98.8% | 1.2% | 0.0% | 100% |
| 10% | **full pipeline** | **100%** | **0.0%** | 0.0% | **100%** |
| 30% | naive | 69.6% | 5.0% | 25.4% | 22.5% |
| 30% | retries + fallback, no judge | 92.9% | 7.1% | 0.0% | 100% |
| 30% | **full pipeline** | **100%** | **0.0%** | 0.0% | **100%** |
| 50% | naive | 50.4% | 10.0% | 39.6% | 10.0% |
| 50% | retries + fallback, no judge | 82.1% | 17.9% | 0.0% | 100% |
| 50% | **full pipeline** | **99.2%** | **0.0%** | 0.8% | **95.0%** |

What this shows:
- **Retries alone make things look better while hiding the worst failures.** With retries but no judge, every run "completes", yet up to 17.9% of the published numbers are wrong. Retries turn missing answers into wrong ones.
- **The judge is what keeps wrong numbers out.** Across all 960 full-pipeline subtasks run with faults switched on, not one wrong number was published. When it could not verify something, it said so (0.8% gaps at a 50% failure rate).
- **The cost is latency.** At a 30% failure rate the median run took 0.23s against 0.16s without the judge, with 1.38 rounds on average.

Full table: [`reports/fault_study.csv`](reports/fault_study.csv). Reproduce: `python scripts/fault_study.py`.

## How each failure is handled

| Layer | What it does | Where |
|---|---|---|
| Timeout | Every agent call has a time budget; a hang becomes a failure, not a stuck run | `call_with_timeout` |
| Retry | Exponential backoff, 3 tries per agent | `Pipeline.worker` |
| Fallback | After its retries, the worker switches to a second, independent engine (DuckDB SQL ↔ pandas) | `Pipeline.worker` |
| Circuit breaker | An agent that keeps failing is skipped in later rounds | `Pipeline.worker` |
| Judge | Rule checks (shares sum to 100, rates in 0–100, no negative revenue, 12 months) **and** an independent recompute with the *other* engine, so the same bug cannot confirm itself | `Pipeline.judge` |
| Replan | Rejected or missing work goes back out, with the agent that produced the bad answer excluded | `Pipeline.replan` |
| Judge failure | If the judge itself fails, the result is "unverified", **never** "accepted" | `Pipeline.judge` |
| Planner failure | If the LLM planner times out, crashes or returns invalid JSON or unknown analyses, a rule-based planner takes over | `Pipeline.planner` |
| Hallucination guard | Every number in the LLM-written summary must match a verified number to its shown precision; otherwise a template summary is used | `grounded()` |
| Graceful degradation | What still fails after all rounds is listed under **Gaps** in the report, never shown as a number | `render_report` |

Every decision is logged as an event and printed in the report under "What went wrong and how it was handled".

## Failure scenarios (saved reports)

[`reports/scenarios/`](reports/scenarios/README.md) has a full report and event trace for each scenario:

| # | Scenario | Outcome |
|---|---|---|
| 01 | No failures | 5/5 accepted, 1 round |
| 02 | Worker crashes once | Retried, 5/5 accepted |
| 03 | DuckDB agent down for one analysis | 3 tries, fallback to pandas, accepted |
| 04 | Worker hangs | 3 timeouts, fallback, accepted |
| 05 | **Silently wrong answer (3% off)** | Judge rejects it, replan avoids that agent, correct answer accepted in round 2 |
| 06 | Same wrong answer, naive pipeline | **Wrong numbers published** |
| 07 | Both engines fail for one analysis | Report ships 4/5 and marks the fifth as a gap |
| 08 | Judge crashes | That result is "unverified" and left out; status "partial" |
| 09 | LLM planner returns garbage | Rule-based planner takes over |
| 10 | LLM summary invents a number | Summary rejected; template summary used |
| 11 | DuckDB down for everything | Circuit breaker routes all work to pandas |

Example from scenario 05:

```
worker   silent_corruption  t3 duckdb (injected, invisible to the worker)
judge    rejected           t3 top_categories: net_revenue for books: 144733.18 but independent recompute gives 140517.65
replan   replan             round 1, subtasks [t3], avoid {t3: [duckdb]}
judge    accepted           t3 top_categories (agent pandas, checked against duckdb)
```

## Run it

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
python scripts/make_data.py                                              # 20,000 synthetic orders, seeded

# ask a question
PYTHONPATH=src python -m mapipe "Which regions and categories drive revenue, and where are returns high?"

# inject failures: agent:kind[:analysis][@attempts]   kinds: crash, hang, corrupt, empty, garbage
PYTHONPATH=src python -m mapipe "Where are returns high?" \
  --fault duckdb:corrupt:return_rate_by_channel@1 --fault duckdb:hang:discount_return_rate

# random failures, and the naive baseline for comparison
PYTHONPATH=src python -m mapipe "Give me the full picture" --random-rate 0.3 --seed 3
PYTHONPATH=src python -m mapipe "Give me the full picture" --random-rate 0.3 --seed 3 --naive

# with an LLM planner and narrator (any OpenAI-compatible endpoint: OpenAI, Groq, Ollama, vLLM)
LLM_MODEL=... LLM_BASE_URL=... LLM_API_KEY=... PYTHONPATH=src python -m mapipe "..." --llm

pytest -q                          # 26 tests, no API calls
python scripts/demo_scenarios.py   # regenerate reports/scenarios/
python scripts/fault_study.py      # regenerate the study
```

## Design notes

- **Why two engines?** A judge that re-runs the same code would agree with a wrong answer. Each analysis is written twice, once as DuckDB SQL and once in pandas, and the judge always checks with the engine the worker did *not* use. A test checks that the two agree on clean data.
- **Parallelism** uses LangGraph's `Send` API: the planner fans out one worker per subtask, and their results merge through reducer-annotated state (`results`, `events`, `agent_failures`). A test confirms that five hanging workers cost about one hang of time, not five.
- **The LLM is optional.** Planning and narration can use an LLM; orchestration, retries, judging and replanning do not depend on one, so the failure behaviour is tested deterministically. The LLM paths are tested with a scripted model, including invalid JSON, unknown analyses, empty plans and invented numbers. No results from a live model are reported here.
- **Data** is synthetic and seeded (`scripts/make_data.py`): 20,000 orders across 5 regions, 3 channels and 5 categories, with discount-driven returns and a Q4 lift. CI checks the CSV regenerates byte for byte.

## Layout

```
src/mapipe/graph.py      LangGraph state, nodes (planner, worker, judge, replan, synthesize), report
src/mapipe/analyses.py   the analysis catalogue, each in SQL and pandas, plus judge rules
src/mapipe/executors.py  DuckDB and pandas engines
src/mapipe/faults.py     fault injection (crash, hang, corrupt, empty, garbage; fixed or random)
src/mapipe/llm.py        OpenAI-compatible client and a scripted model for tests
scripts/                 data generator, failure scenarios, fault-injection study
reports/                 study results, scenario reports, graph diagram
```
