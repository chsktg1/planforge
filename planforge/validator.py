"""Independent schedule validator.

Deliberately shares no code with the solver (no OR-Tools import): it
re-checks a finished schedule against every constraint from plain data, so
a modelling bug in solver.py cannot rubber-stamp its own output. The
service runs this on every solver result before persisting it, and the
/validate endpoint exposes it for schedules produced elsewhere.

Checks: every task scheduled exactly once, no unknown tasks, duration
matches, release/deadline windows, finish-to-start precedence, resource
capacity at every minute (sweep line, downtime counts as full capacity),
and pinned starts.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Entry, Problem


@dataclass(frozen=True)
class Violation:
    code: str
    message: str


def validate(problem: Problem, entries: list[Entry]) -> list[Violation]:
    violations: list[Violation] = []
    tasks = {t.key: t for t in problem.tasks}
    by_key: dict[str, Entry] = {}

    for entry in entries:
        if entry.task_key not in tasks:
            violations.append(
                Violation("unknown_task", f"entry for unknown task '{entry.task_key}'")
            )
        elif entry.task_key in by_key:
            violations.append(
                Violation("duplicate_task", f"task '{entry.task_key}' scheduled twice")
            )
        else:
            by_key[entry.task_key] = entry

    for key in tasks:
        if key not in by_key:
            violations.append(
                Violation("missing_task", f"task '{key}' is not scheduled")
            )

    for key, entry in by_key.items():
        task = tasks[key]
        if entry.end - entry.start != task.duration:
            violations.append(
                Violation(
                    "duration",
                    f"task '{key}' runs {entry.end - entry.start} min, "
                    f"expected {task.duration}",
                )
            )
        if entry.start < 0 or entry.end > problem.horizon:
            violations.append(
                Violation(
                    "horizon",
                    f"task '{key}' [{entry.start}, {entry.end}) is outside "
                    f"the horizon [0, {problem.horizon})",
                )
            )
        if entry.start < task.release:
            violations.append(
                Violation(
                    "release",
                    f"task '{key}' starts at {entry.start}, before its "
                    f"release {task.release}",
                )
            )
        deadline = task.deadline if task.deadline is not None else problem.horizon
        if entry.end > deadline:
            violations.append(
                Violation(
                    "deadline",
                    f"task '{key}' ends at {entry.end}, after its deadline {deadline}",
                )
            )
        if key in problem.pins and entry.start != problem.pins[key]:
            violations.append(
                Violation(
                    "pin",
                    f"task '{key}' starts at {entry.start}, pinned to "
                    f"{problem.pins[key]}",
                )
            )
        for pred in task.predecessors:
            if pred in by_key and entry.start < by_key[pred].end:
                violations.append(
                    Violation(
                        "precedence",
                        f"task '{key}' starts at {entry.start} before "
                        f"predecessor '{pred}' ends at {by_key[pred].end}",
                    )
                )

    # Capacity sweep per resource: events at interval boundaries, downtime
    # consumes the full capacity.
    for resource in problem.resources:
        events: list[tuple[int, int, str]] = []  # (minute, delta, label)
        for key, entry in by_key.items():
            task = tasks[key]
            if task.resource_key == resource.key:
                events.append((entry.start, task.demand, key))
                events.append((entry.end, -task.demand, key))
        for down in problem.downtime:
            if down.resource_key == resource.key:
                events.append((down.start, resource.capacity, "downtime"))
                events.append((down.end, -resource.capacity, "downtime"))
        # Ends before starts at the same minute: [start, end) semantics.
        events.sort(key=lambda e: (e[0], e[1]))
        load = 0
        i = 0
        while i < len(events):
            minute = events[i][0]
            while i < len(events) and events[i][0] == minute:
                load += events[i][1]
                i += 1
            if load > resource.capacity:
                violations.append(
                    Violation(
                        "capacity",
                        f"resource '{resource.key}' load {load} exceeds "
                        f"capacity {resource.capacity} at minute {minute}",
                    )
                )
                break  # one capacity violation per resource is enough signal

    return violations
