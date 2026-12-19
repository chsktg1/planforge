"""CP-SAT scheduling model (OR-Tools).

Model:
- one interval variable per task (start, duration, end)
- release/deadline windows as bounds on start/end
- finish-to-start precedence along dependency edges
- a cumulative constraint per resource: tasks demand capacity units,
  downtime windows are fixed intervals demanding the full capacity
- optional pins (completed tasks during a replan) fixing exact starts
- objective: minimize makespan, tie-broken by earliest total start time

Explainable infeasibility: every constraint group (a task window, a
precedence edge, a resource capacity, a downtime window, a pin) is guarded
by an assumption literal. When CP-SAT proves infeasibility,
SufficientAssumptionsForInfeasibility returns a core of those literals,
which we translate back into named constraints a planner can act on
("deadline of harvest_qc", "capacity of incubator_bank", ...) instead of a
bare INFEASIBLE.
"""

from __future__ import annotations

import time

from ortools.sat.python import cp_model

from .models import Conflict, Entry, Problem, SolveResult


def solve(problem: Problem, time_limit_seconds: float = 10.0) -> SolveResult:
    started = time.monotonic()
    model = cp_model.CpModel()
    horizon = problem.horizon

    starts: dict[str, cp_model.IntVar] = {}
    ends: dict[str, cp_model.IntVar] = {}
    intervals: dict[str, cp_model.IntervalVar] = {}
    for task in problem.tasks:
        start = model.new_int_var(0, horizon, f"start_{task.key}")
        end = model.new_int_var(0, horizon, f"end_{task.key}")
        intervals[task.key] = model.new_interval_var(
            start, task.duration, end, f"interval_{task.key}"
        )
        starts[task.key] = start
        ends[task.key] = end

    # Assumption literal -> human-readable conflict, per constraint group.
    assumptions: list[cp_model.IntVar] = []
    descriptions: dict[int, Conflict] = {}

    def guard(kind: str, description: str) -> cp_model.IntVar:
        lit = model.new_bool_var(f"assume_{len(assumptions)}")
        assumptions.append(lit)
        descriptions[lit.index] = Conflict(kind=kind, description=description)
        return lit

    # Timing windows.
    for task in problem.tasks:
        deadline = task.deadline if task.deadline is not None else horizon
        if task.release > 0 or deadline < horizon:
            lit = guard(
                "window",
                f"timing window of task '{task.key}' "
                f"(release {task.release}, deadline {deadline}, "
                f"duration {task.duration})",
            )
            model.add(starts[task.key] >= task.release).only_enforce_if(lit)
            model.add(ends[task.key] <= deadline).only_enforce_if(lit)

    # Precedence.
    for task in problem.tasks:
        for pred in task.predecessors:
            lit = guard(
                "precedence",
                f"precedence '{pred}' must finish before '{task.key}' starts",
            )
            model.add(starts[task.key] >= ends[pred]).only_enforce_if(lit)

    # Resource capacities (cumulative), downtime as full-capacity blockers.
    for resource in problem.resources:
        res_intervals: list[cp_model.IntervalVar] = []
        demands: list[int] = []
        for task in problem.tasks:
            if task.resource_key == resource.key:
                res_intervals.append(intervals[task.key])
                demands.append(task.demand)
        for i, down in enumerate(problem.downtime):
            if down.resource_key != resource.key:
                continue
            blocker = model.new_fixed_size_interval_var(
                down.start, down.end - down.start, f"downtime_{resource.key}_{i}"
            )
            res_intervals.append(blocker)
            demands.append(resource.capacity)
        if not res_intervals:
            continue
        lit = guard(
            "capacity",
            f"capacity of resource '{resource.key}' "
            f"({resource.capacity} unit(s); tasks and downtime compete for it)",
        )
        model.add_cumulative(res_intervals, demands, resource.capacity).only_enforce_if(
            lit
        )

    # Downtime windows also get their own named group so a conflict core can
    # point at the specific outage, not just the resource. The blocker above
    # enforces it; this literal records it as an assumption tied to a
    # tautology-free restatement: no task on the resource may overlap it.
    # (Kept separate from capacity so explanations can name the outage.)
    for down in problem.downtime:
        lit = guard(
            "downtime",
            f"downtime of resource '{down.resource_key}' "
            f"from minute {down.start} to {down.end}"
            + (f" ({down.reason})" if down.reason else ""),
        )
        for task in problem.tasks:
            if task.resource_key != down.resource_key:
                continue
            before = model.new_bool_var(f"before_down_{task.key}_{down.start}")
            model.add(ends[task.key] <= down.start).only_enforce_if([lit, before])
            model.add(starts[task.key] >= down.end).only_enforce_if(
                [lit, before.negated()]
            )

    # Pins (completed work that a replan must preserve).
    for task_key, fixed_start in problem.pins.items():
        lit = guard(
            "pin",
            f"task '{task_key}' is pinned to start at minute {fixed_start} "
            f"(already completed / in progress)",
        )
        model.add(starts[task_key] == fixed_start).only_enforce_if(lit)

    makespan = model.new_int_var(0, horizon, "makespan")
    if problem.tasks:
        model.add_max_equality(makespan, [ends[t.key] for t in problem.tasks])
        # Makespan dominates; sum of starts only breaks ties toward
        # front-loaded schedules.
        tie_weight = horizon * len(problem.tasks) + 1
        model.minimize(
            makespan * tie_weight + sum(starts[t.key] for t in problem.tasks)
        )

    model.add_assumptions(assumptions)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    solver.parameters.num_search_workers = 8
    status = solver.solve(model)
    wall = time.monotonic() - started

    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        entries = [
            Entry(
                task_key=t.key,
                start=solver.value(starts[t.key]),
                end=solver.value(ends[t.key]),
            )
            for t in problem.tasks
        ]
        entries.sort(key=lambda e: (e.start, e.task_key))
        return SolveResult(
            status="optimal" if status == cp_model.OPTIMAL else "feasible",
            entries=entries,
            makespan=solver.value(makespan) if problem.tasks else 0,
            wall_time_seconds=wall,
        )

    if status == cp_model.INFEASIBLE:
        core = solver.sufficient_assumptions_for_infeasibility()
        conflicts = [descriptions[i] for i in core if i in descriptions]
        return SolveResult(
            status="infeasible", conflicts=conflicts, wall_time_seconds=wall
        )

    # UNKNOWN (time limit hit without a solution or a proof): report as
    # infeasible-with-no-core would be a lie, so surface it distinctly.
    return SolveResult(
        status="unknown",
        conflicts=[
            Conflict(
                kind="solver",
                description=f"no solution or infeasibility proof within "
                f"{time_limit_seconds}s",
            )
        ],
        wall_time_seconds=wall,
    )
