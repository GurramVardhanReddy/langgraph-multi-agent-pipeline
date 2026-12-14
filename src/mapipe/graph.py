"""The LangGraph pipeline: plan -> parallel workers -> judge -> (replan) -> report.

    planner ──fan-out──▶ worker × N (in parallel) ──▶ judge ──┬──▶ synthesize ──▶ END
                              ▲                               │
                              └──────fan-out────── replan ◀───┘ (rejected or missing work)

Failure handling, from the inside out:
  1. retry      each worker retries a failing agent with exponential backoff
  2. fallback   after its retries run out, the worker switches to the other engine
  3. breaker    an agent that keeps failing is skipped in later rounds (circuit breaker)
  4. judge      every result is recomputed independently; wrong answers are rejected
  5. replan     rejected or missing subtasks go back out, avoiding the agent that failed
  6. degrade    whatever still fails is reported as a gap, never as a number
"""
from __future__ import annotations

import json
import math
import operator
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

import pandas as pd
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, ValidationError

from .analyses import ANALYSES
from .executors import EXECUTORS, FALLBACK, PRIMARY, other
from .faults import AgentCrash, AgentTimeout, FaultPlan
from .llm import ChatModel

_POOL = ThreadPoolExecutor(max_workers=64, thread_name_prefix="agent")


@dataclass
class Config:
    max_attempts: int = 3  # tries per agent before falling back
    backoff_base: float = 0.02  # seconds; doubles on each retry
    timeout_s: float = 2.0  # per agent call
    max_rounds: int = 2  # how many times the judge may send work back
    breaker_threshold: int = 3  # failures before an agent is skipped
    rel_tol: float = 1e-6
    retries: bool = True
    fallback: bool = True
    judge: bool = True  # False gives the naive pipeline used as a baseline

    @classmethod
    def naive(cls) -> "Config":
        return cls(retries=False, fallback=False, judge=False, max_rounds=0)


def merge_counts(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    for k, v in (b or {}).items():
        out[k] = out.get(k, 0) + v
    return out


class State(TypedDict, total=False):
    question: str
    subtasks: list[dict]
    pending: list[dict]
    round: int
    results: Annotated[list[dict], operator.add]
    verdicts: dict
    events: Annotated[list[dict], operator.add]
    agent_failures: Annotated[dict, merge_counts]
    planner: str
    status: str
    narrative: str
    narrator: str
    report: str


def ev(node: str, event: str, **detail: Any) -> dict:
    return {"t": time.time(), "node": node, "event": event, **detail}


def call_with_timeout(fn, timeout_s: float):
    fut = _POOL.submit(fn)
    try:
        return fut.result(timeout=timeout_s)
    except FutureTimeout:
        raise AgentTimeout(f"no answer within {timeout_s:.2f}s") from None


# ---------------------------------------------------------------- planner
class PlanItem(BaseModel):
    analysis: str
    why: str = ""


class Plan(BaseModel):
    subtasks: list[PlanItem]


PLANNER_SYSTEM = (
    "You are the planning agent in a data-analysis team. Break the user's question into "
    "independent analyses that other agents will run in parallel. Choose only from the "
    "catalogue. Reply with JSON only, in the form "
    '{"subtasks": [{"analysis": "<name>", "why": "<one short reason>"}]}.'
)


def catalogue() -> str:
    return "\n".join(f"- {a.name}: {a.description}" for a in ANALYSES.values())


def rule_plan(question: str) -> list[PlanItem]:
    q = question.lower()
    chosen = [a for a in ANALYSES.values() if any(k in q for k in a.keywords)]
    chosen = chosen or list(ANALYSES.values())
    return [PlanItem(analysis=a.name, why="keyword match" if len(chosen) < len(ANALYSES) else "broad question") for a in chosen]


def parse_plan(text: str) -> list[PlanItem]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object in planner reply")
    plan = Plan.model_validate(json.loads(m.group(0)))
    unknown = [p.analysis for p in plan.subtasks if p.analysis not in ANALYSES]
    if unknown:
        raise ValueError(f"unknown analyses {unknown}")
    if not plan.subtasks:
        raise ValueError("empty plan")
    seen, items = set(), []
    for p in plan.subtasks:
        if p.analysis not in seen:
            seen.add(p.analysis)
            items.append(p)
    return items


# ---------------------------------------------------------------- judge checks
def rule_checks(df: pd.DataFrame, checks: tuple[str, ...]) -> list[str]:
    problems = []
    for c in checks:
        kind, arg = c.split(":")
        if kind == "non_negative" and (df[arg].dropna() < 0).any():
            problems.append(f"{arg} has negative values")
        elif kind == "percentage" and not df[arg].dropna().between(0, 100).all():
            problems.append(f"{arg} outside 0-100")
        elif kind == "sums_to_100" and abs(df[arg].sum() - 100) > 1e-6:
            problems.append(f"{arg} sums to {df[arg].sum():.4f}, not 100")
        elif kind == "row_count" and len(df) != int(arg):
            problems.append(f"expected {arg} rows, got {len(df)}")
    return problems


def compare(got: pd.DataFrame, ref: pd.DataFrame, key: str, rel_tol: float) -> list[str]:
    if list(got.columns) != list(ref.columns):
        return [f"columns {list(got.columns)} != {list(ref.columns)}"]
    if len(got) != len(ref) or list(got[key]) != list(ref[key]):
        return [f"rows differ: {len(got)} vs {len(ref)} expected"]
    problems = []
    for col in got.columns:
        if col == key or not pd.api.types.is_numeric_dtype(ref[col]):
            continue
        for k, a, b in zip(ref[key], got[col], ref[col]):
            if (pd.isna(a) and pd.isna(b)) or math.isclose(a, b, rel_tol=rel_tol, abs_tol=1e-9):
                continue
            problems.append(f"{col} for {k}: {a:.4f} but independent recompute gives {b:.4f}")
            break
    return problems


# ---------------------------------------------------------------- narrative
NARRATOR_SYSTEM = (
    "You are the reporting agent. Write 3 to 5 plain sentences answering the question, "
    "using ONLY numbers that appear in the verified results. Do not invent numbers."
)
_NUM = re.compile(r"-?\d[\d,]*\.?\d*")


def grounded(text: str, accepted: dict[str, pd.DataFrame]) -> tuple[bool, list[str]]:
    """Every number in the narrative must match a verified number (to its shown precision)."""
    pool = [float(v) for df in accepted.values() for v in df.select_dtypes("number").to_numpy().ravel() if pd.notna(v)]
    bad = []
    for tok in _NUM.findall(text):
        tok_clean = tok.replace(",", "").rstrip(".")
        try:
            x = float(tok_clean)
        except ValueError:
            continue
        if x.is_integer() and abs(x) <= 31:  # small counts, list markers, days, "-03" in dates
            continue
        if 2000 <= x <= 2100 and x.is_integer():  # years in month labels
            continue
        decimals = len(tok_clean.split(".")[1]) if "." in tok_clean else 0
        tol = 0.5 * 10 ** (-decimals)
        if not any(abs(x - v) <= tol + 1e-9 for v in pool):
            bad.append(tok)
    return (not bad), bad


def template_narrative(accepted: dict[str, pd.DataFrame]) -> str:
    """A deterministic summary built straight from verified results."""
    s = []
    if "revenue_by_region" in accepted:
        d = accepted["revenue_by_region"].sort_values("net_revenue", ascending=False).iloc[0]
        s.append(f"{d['region']} brings in the most net revenue ({d['net_revenue']:,.2f}).")
    if "monthly_revenue" in accepted:
        d = accepted["monthly_revenue"].sort_values("net_revenue", ascending=False).iloc[0]
        s.append(f"The strongest month is {d['month']} ({d['net_revenue']:,.2f}).")
    if "top_categories" in accepted:
        d = accepted["top_categories"].sort_values("share_pct", ascending=False).iloc[0]
        s.append(f"{d['category'].capitalize()} is the largest category with {d['share_pct']:.2f}% of net revenue.")
    if "return_rate_by_channel" in accepted:
        d = accepted["return_rate_by_channel"].sort_values("return_rate_pct", ascending=False).iloc[0]
        s.append(f"The {d['channel']} channel has the highest return rate ({d['return_rate_pct']:.2f}%).")
    if "discount_return_rate" in accepted:
        df = accepted["discount_return_rate"].sort_values("discount")
        s.append(
            f"Return rate rises from {df['return_rate_pct'].iloc[0]:.2f}% with no discount "
            f"to {df['return_rate_pct'].iloc[-1]:.2f}% at the deepest discount."
        )
    if "aov_by_channel" in accepted:
        d = accepted["aov_by_channel"].sort_values("avg_order_value", ascending=False).iloc[0]
        s.append(f"The {d['channel']} channel has the highest average order value ({d['avg_order_value']:,.2f}).")
    return " ".join(s)


def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            cells.append("" if pd.isna(v) else f"{v:,.2f}" if isinstance(v, float) else str(v))
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows)


# ---------------------------------------------------------------- the graph
@dataclass
class Pipeline:
    df: pd.DataFrame
    config: Config = field(default_factory=Config)
    faults: FaultPlan = field(default_factory=FaultPlan)
    planner_llm: ChatModel | None = None
    narrator_llm: ChatModel | None = None

    # -- helpers
    def _llm_call(self, agent: str, model: ChatModel, system: str, user: str) -> str:
        kind = self.faults.pick(agent)

        def work():
            if kind == "crash":
                raise AgentCrash(f"{agent} LLM call failed")
            if kind == "hang":
                time.sleep(self.config.timeout_s * 1.5)
            if kind == "garbage":
                return "Sure! Here is what I think you should look at: revenue, and maybe returns."
            return model.complete(system, user)

        return call_with_timeout(work, self.config.timeout_s)

    def _run_agent(self, agent: str, analysis_name: str) -> tuple[pd.DataFrame, str | None]:
        analysis = ANALYSES[analysis_name]
        kind = self.faults.pick(agent, analysis_name)

        def work():
            if kind == "crash":
                raise AgentCrash(f"{agent} crashed while running {analysis_name}")
            if kind == "hang":
                time.sleep(self.config.timeout_s * 1.5)
            out = EXECUTORS[agent].run(analysis, self.df)
            if kind == "corrupt":  # a plausible but wrong answer: one metric off by 3%
                col = next(c for c in out.select_dtypes("number").columns if c != analysis.key)
                out = out.assign(**{col: out[col] * 1.03})
            if kind == "empty":
                out = out.iloc[0:0]
            return out

        return call_with_timeout(work, self.config.timeout_s), kind

    # -- nodes
    def planner(self, state: State) -> dict:
        q = state["question"]
        events = [ev("planner", "start", question=q)]
        items, used = None, "rules"
        if self.planner_llm is not None:
            try:
                reply = self._llm_call("planner", self.planner_llm, PLANNER_SYSTEM, f"Catalogue:\n{catalogue()}\n\nQuestion: {q}")
                items, used = parse_plan(reply), f"llm:{self.planner_llm.name}"
            except (AgentCrash, AgentTimeout, ValueError, ValidationError, json.JSONDecodeError, Exception) as e:
                events.append(ev("planner", "planner_failed", error=f"{type(e).__name__}: {e}", action="fall back to rule-based planner"))
        if items is None:
            items = rule_plan(q)
        subtasks = [{"id": f"t{i + 1}", "analysis": p.analysis, "why": p.why, "avoid": []} for i, p in enumerate(items)]
        events.append(ev("planner", "plan", planner=used, subtasks=[s["analysis"] for s in subtasks]))
        return {"subtasks": subtasks, "pending": subtasks, "round": 0, "planner": used, "events": events}

    def fan_out(self, state: State) -> list[Send]:
        return [
            Send("worker", {"subtask": st, "round": state["round"], "agent_failures": state.get("agent_failures", {})})
            for st in state["pending"]
        ]

    def worker(self, payload: dict) -> dict:
        cfg, st, rnd = self.config, payload["subtask"], payload["round"]
        failures = payload.get("agent_failures") or {}
        agents = [a for a in (PRIMARY, FALLBACK) if a not in st["avoid"]] or [PRIMARY, FALLBACK]
        if not cfg.fallback:
            agents = agents[:1]
        events, fails, attempts = [], {}, []
        tripped = [a for a in agents if failures.get(a, 0) >= cfg.breaker_threshold]
        if tripped and len(tripped) < len(agents):
            agents = [a for a in agents if a not in tripped]
            events.append(ev("worker", "breaker_open", subtask=st["id"], skipped=tripped, failures=failures))
        t0 = time.perf_counter()
        for n, agent in enumerate(agents):
            tries = cfg.max_attempts if cfg.retries else 1
            for i in range(1, tries + 1):
                try:
                    out, injected = self._run_agent(agent, st["analysis"])
                    if out.empty:
                        raise AgentCrash("returned no rows")
                    attempts.append({"agent": agent, "try": i, "outcome": "ok", "injected": injected})
                    if injected == "corrupt":  # the worker cannot see this; only the judge can
                        events.append(ev("worker", "silent_corruption", subtask=st["id"], agent=agent, note="injected, invisible to the worker"))
                    events.append(ev("worker", "done", subtask=st["id"], analysis=st["analysis"], agent=agent, tries=i, round=rnd))
                    return {
                        "results": [{
                            "id": st["id"], "analysis": st["analysis"], "round": rnd, "status": "ok", "agent": agent,
                            "attempts": attempts, "data": out.to_dict("records"), "error": None,
                            "latency_s": round(time.perf_counter() - t0, 4),
                        }],
                        "events": events,
                        "agent_failures": fails,
                    }
                except Exception as e:  # noqa: BLE001 - any agent failure is handled the same way
                    kind = "timeout" if isinstance(e, AgentTimeout) else "crash"
                    attempts.append({"agent": agent, "try": i, "outcome": kind, "error": str(e)})
                    fails[agent] = fails.get(agent, 0) + 1
                    events.append(ev("worker", "attempt_failed", subtask=st["id"], agent=agent, attempt=i, kind=kind, error=str(e)))
                    if i < tries:
                        time.sleep(cfg.backoff_base * 2 ** (i - 1))
            events.append(ev("worker", "agent_gave_up", subtask=st["id"], agent=agent, tries=tries))
            if n + 1 < len(agents):
                events.append(ev("worker", "fallback", subtask=st["id"], from_agent=agent, to_agent=agents[n + 1]))
        return {
            "results": [{
                "id": st["id"], "analysis": st["analysis"], "round": rnd, "status": "failed", "agent": None,
                "attempts": attempts, "data": [], "error": attempts[-1]["error"] if attempts else "not run",
                "latency_s": round(time.perf_counter() - t0, 4),
            }],
            "events": events,
            "agent_failures": fails,
        }

    def latest(self, state: State) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in state.get("results", []):
            if r["id"] not in out or r["round"] >= out[r["id"]]["round"]:
                out[r["id"]] = r
        return out

    def judge(self, state: State) -> dict:
        cfg, latest = self.config, self.latest(state)
        verdicts, events = dict(state.get("verdicts") or {}), []
        for st in state["subtasks"]:
            r = latest.get(st["id"])
            prev = verdicts.get(st["id"])
            if r is not None and prev and prev["verdict"] in ("accepted", "accepted_unchecked") and prev["round"] == r["round"]:
                continue
            if r is None or r["status"] != "ok":
                verdicts[st["id"]] = {"verdict": "missing", "round": r["round"] if r else -1, "reasons": [r["error"] if r else "never ran"]}
                events.append(ev("judge", "missing", subtask=st["id"], analysis=st["analysis"]))
                continue
            if not cfg.judge:
                verdicts[st["id"]] = {"verdict": "accepted_unchecked", "round": r["round"], "reasons": [], "agent": r["agent"]}
                continue
            analysis = ANALYSES[st["analysis"]]
            got = pd.DataFrame(r["data"])
            reasons = rule_checks(got, analysis.checks)
            ref_agent = other(r["agent"])
            try:
                kind = self.faults.pick("judge", st["analysis"])

                def recompute():
                    if kind == "crash":
                        raise AgentCrash("judge crashed while recomputing")
                    if kind == "hang":
                        time.sleep(cfg.timeout_s * 1.5)
                    return EXECUTORS[ref_agent].run(analysis, self.df)

                ref = call_with_timeout(recompute, cfg.timeout_s)
                reasons += compare(got, ref, analysis.key, cfg.rel_tol)
            except Exception as e:  # noqa: BLE001
                verdicts[st["id"]] = {"verdict": "unverified", "round": r["round"], "reasons": [f"judge failed: {e}"], "agent": r["agent"]}
                events.append(ev("judge", "judge_failed", subtask=st["id"], error=str(e), action="treat as unverified, never as accepted"))
                continue
            verdict = "rejected" if reasons else "accepted"
            verdicts[st["id"]] = {"verdict": verdict, "round": r["round"], "reasons": reasons, "agent": r["agent"], "checked_with": ref_agent}
            events.append(ev("judge", verdict, subtask=st["id"], analysis=st["analysis"], agent=r["agent"], reasons=reasons))
        return {"verdicts": verdicts, "events": events}

    def after_judge(self, state: State) -> str:
        bad = [k for k, v in state["verdicts"].items() if v["verdict"] in ("rejected", "missing", "unverified")]
        if bad and state["round"] < self.config.max_rounds:
            return "replan"
        return "synthesize"

    def replan(self, state: State) -> dict:
        pending = []
        for st in state["subtasks"]:
            v = state["verdicts"][st["id"]]
            if v["verdict"] in ("rejected", "missing", "unverified"):
                avoid = [v["agent"]] if v["verdict"] == "rejected" and v.get("agent") else []
                pending.append({**st, "avoid": avoid})
        rnd = state["round"] + 1
        return {
            "pending": pending,
            "round": rnd,
            "events": [ev("replan", "replan", round=rnd, subtasks=[p["id"] for p in pending], avoid={p["id"]: p["avoid"] for p in pending})],
        }

    def synthesize(self, state: State) -> dict:
        latest, verdicts = self.latest(state), state["verdicts"]
        ok_verdicts = ("accepted", "accepted_unchecked")
        accepted = {
            st["analysis"]: pd.DataFrame(latest[st["id"]]["data"])
            for st in state["subtasks"]
            if verdicts[st["id"]]["verdict"] in ok_verdicts
        }
        n, k = len(state["subtasks"]), len(accepted)
        status = "complete" if k == n else "partial" if k else "failed"
        events = []
        narrative, narrator = template_narrative(accepted), "template"
        if self.narrator_llm is not None and accepted:
            payload = {a: df.to_dict("records") for a, df in accepted.items()}
            try:
                text = self._llm_call(
                    "narrator", self.narrator_llm, NARRATOR_SYSTEM,
                    f"Question: {state['question']}\nVerified results (JSON):\n{json.dumps(payload, default=str)}",
                )
                ok, bad = grounded(text, accepted)
                if ok:
                    narrative, narrator = text.strip(), f"llm:{self.narrator_llm.name}"
                else:
                    events.append(ev("synthesize", "narrative_rejected", unsupported_numbers=bad, action="use template summary"))
            except Exception as e:  # noqa: BLE001
                events.append(ev("synthesize", "narrator_failed", error=str(e), action="use template summary"))
        events.append(ev("synthesize", "done", status=status, accepted=k, total=n))
        return {"status": status, "narrative": narrative, "narrator": narrator, "events": events}

    # -- build
    def build(self):
        g = StateGraph(State)
        g.add_node("planner", self.planner)
        g.add_node("worker", self.worker)
        g.add_node("judge", self.judge)
        g.add_node("replan", self.replan)
        g.add_node("synthesize", self.synthesize)
        g.add_edge(START, "planner")
        g.add_conditional_edges("planner", self.fan_out, ["worker"])
        g.add_edge("worker", "judge")
        g.add_conditional_edges("judge", self.after_judge, {"replan": "replan", "synthesize": "synthesize"})
        g.add_conditional_edges("replan", self.fan_out, ["worker"])
        g.add_edge("synthesize", END)
        return g.compile()

    def run(self, question: str) -> dict:
        t0 = time.perf_counter()
        state = self.build().invoke({"question": question, "results": [], "events": [], "agent_failures": {}, "verdicts": {}})
        state["elapsed_s"] = round(time.perf_counter() - t0, 3)
        state["report"] = render_report(state, self.latest(state))
        return state


def render_report(state: dict, latest: dict[str, dict]) -> str:
    verdicts = state["verdicts"]
    out = [
        f"# {state['question']}",
        "",
        f"**Status:** {state['status']}  ·  **Planner:** {state['planner']}  ·  **Rounds:** {state['round'] + 1}  ·  "
        f"**Narrative:** {state['narrator']}  ·  **Time:** {state['elapsed_s']}s",
        "",
        "## Summary",
        "",
        state["narrative"] or "_No verified results to summarise._",
        "",
    ]
    gaps = []
    for st in state["subtasks"]:
        v, r = verdicts[st["id"]], latest[st["id"]]
        tries = len(r["attempts"])
        head = f"## {st['id']} · {st['analysis']} — {v['verdict']}"
        meta = f"_agent: {r['agent'] or 'none'} · attempts: {tries} · round: {r['round']}"
        meta += f" · checked against: {v['checked_with']}_" if v.get("checked_with") else "_"
        out += [head, "", meta, ""]
        if v["verdict"] in ("accepted", "accepted_unchecked"):
            out += [md_table(pd.DataFrame(r["data"])), ""]
        else:
            gaps.append(f"- **{st['analysis']}**: {v['verdict']} — {'; '.join(map(str, v['reasons']))}")
            out += ["_Not reported: this result could not be verified._", ""]
    if gaps:
        out += ["## Gaps", "", *gaps, ""]
    incidents = [e for e in state["events"] if e["event"] not in ("start", "plan", "done", "accepted")]
    if incidents:
        out += ["## What went wrong and how it was handled", ""]
        for e in incidents:
            detail = {k: v for k, v in e.items() if k not in ("t", "node", "event")}
            out.append(f"- `{e['node']}` **{e['event']}** {json.dumps(detail, default=str)}")
        out.append("")
    return "\n".join(out)
