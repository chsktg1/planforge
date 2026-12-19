"""Domain model for planforge.

Time is integer minutes from the start of the planning horizon (minute 0).
A plan is a set of tasks that each occupy `demand` units of one resource
(machine / station / crew) for `duration` minutes, subject to release and
deadline windows and finish-to-start precedence between tasks. Resources
have a capacity (how many demand units can run at once) and may have
downtime windows during which nothing can run on them.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Resource:
    key: str
    name: str
    capacity: int = 1


@dataclass(frozen=True)
class Task:
    key: str
    name: str
    duration: int  # minutes, > 0
    resource_key: str
    demand: int = 1
    release: int = 0  # earliest start, minutes from horizon start
    deadline: int | None = None  # latest end; None = horizon end
    predecessors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Downtime:
    resource_key: str
    start: int
    end: int
    reason: str = ""


@dataclass
class Problem:
    horizon: int  # minutes
    resources: list[Resource]
    tasks: list[Task]
    downtime: list[Downtime] = field(default_factory=list)
    # Tasks pinned to an exact start (completed work during a replan).
    pins: dict[str, int] = field(default_factory=dict)

    def resource(self, key: str) -> Resource:
        return next(r for r in self.resources if r.key == key)

    def task(self, key: str) -> Task:
        return next(t for t in self.tasks if t.key == key)


@dataclass(frozen=True)
class Entry:
    task_key: str
    start: int
    end: int


@dataclass
class Conflict:
    """One constraint group in a sufficient infeasibility core."""

    kind: str  # window | precedence | capacity | downtime | pin
    description: str


@dataclass
class SolveResult:
    status: str  # optimal | feasible | infeasible
    entries: list[Entry] = field(default_factory=list)
    makespan: int | None = None
    conflicts: list[Conflict] = field(default_factory=list)
    solver: str = "ortools-cp-sat"
    wall_time_seconds: float = 0.0
