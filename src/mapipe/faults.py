"""Fault injection: make agents fail on purpose to show how the pipeline copes.

A fault is attached to an agent and fires on chosen attempts:

    crash    the agent raises an exception (e.g. a dropped connection)
    hang     the agent never answers in time and hits the timeout
    corrupt  the agent returns a plausible but wrong answer (numbers off by a few %)
    empty    the agent returns nothing
    garbage  (planner/narrator only) the LLM returns text that is not valid JSON

Rules are matched by agent ("duckdb", "pandas", "planner", "judge", "narrator")
and analysis name ("*" matches any). `attempts` lists the 1-based attempts the
fault fires on; an empty tuple means every attempt (a persistent failure).
"""
from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field

KINDS = ("crash", "hang", "corrupt", "empty", "garbage")


class AgentCrash(RuntimeError):
    """An agent failed with an exception."""


class AgentTimeout(TimeoutError):
    """An agent did not answer within its time budget."""


@dataclass(frozen=True)
class FaultRule:
    agent: str
    kind: str
    analysis: str = "*"
    attempts: tuple[int, ...] = ()  # () = every attempt

    def matches(self, agent: str, analysis: str, attempt: int) -> bool:
        return (
            self.agent == agent
            and self.analysis in ("*", analysis)
            and (not self.attempts or attempt in self.attempts)
        )

    @classmethod
    def parse(cls, spec: str) -> "FaultRule":
        """Parse `agent:kind[:analysis][@1,2]`, e.g. `duckdb:crash:monthly_revenue@1`."""
        attempts: tuple[int, ...] = ()
        if "@" in spec:
            spec, at = spec.split("@", 1)
            attempts = tuple(int(x) for x in at.split(","))
        parts = spec.split(":")
        if len(parts) < 2 or parts[1] not in KINDS:
            raise ValueError(f"bad fault spec {spec!r}; expected agent:kind[:analysis][@attempts]")
        return cls(parts[0], parts[1], parts[2] if len(parts) > 2 else "*", attempts)


@dataclass
class FaultPlan:
    rules: list[FaultRule] = field(default_factory=list)
    # random faults for the robustness study: probability per agent call
    random_rate: float = 0.0
    random_kinds: tuple[str, ...] = ("crash", "hang", "corrupt", "empty")
    random_agents: tuple[str, ...] = ("duckdb", "pandas")
    seed: int = 0
    _rng: random.Random = field(init=False, repr=False)
    _lock: threading.Lock = field(init=False, repr=False, default_factory=threading.Lock)
    _calls: dict = field(init=False, repr=False, default_factory=dict)

    def __post_init__(self):
        self._rng = random.Random(self.seed)

    def pick(self, agent: str, analysis: str = "*") -> str | None:
        """Decide whether this call fails. Attempts are counted per (agent, analysis)
        across the whole run, so `@1` means "the first time this agent runs it"."""
        with self._lock:
            attempt = self._calls.get((agent, analysis), 0) + 1
            self._calls[(agent, analysis)] = attempt
        for rule in self.rules:
            if rule.matches(agent, analysis, attempt):
                return rule.kind
        if self.random_rate and agent in self.random_agents:
            with self._lock:
                if self._rng.random() < self.random_rate:
                    return self._rng.choice(self.random_kinds)
        return None

    @classmethod
    def from_specs(cls, specs: list[str]) -> "FaultPlan":
        return cls(rules=[FaultRule.parse(s) for s in specs])
