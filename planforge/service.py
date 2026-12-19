"""Plan persistence, solving, and replanning.

Flow for both solve and replan: load the plan from PostgreSQL, build a
Problem, run CP-SAT, run the independent validator over the result, and
only then persist the run. A solver result the validator rejects is a bug,
not a schedule, so it raises instead of being stored.
"""

from __future__ import annotations

import json

from . import db, solver, validator
from .models import Downtime, Entry, Problem, Resource, Task


class PlanError(ValueError):
    """Bad plan definition or replan request (HTTP 422)."""


class NotFound(LookupError):
    pass


def _check_acyclic(tasks: list[Task]) -> None:
    """Kahn's algorithm; a precedence cycle is a definition error, caught
    at create time rather than left for the solver to report."""
    indegree = {t.key: 0 for t in tasks}
    children: dict[str, list[str]] = {t.key: [] for t in tasks}
    for t in tasks:
        for pred in t.predecessors:
            children[pred].append(t.key)
            indegree[t.key] += 1
    queue = [k for k, d in indegree.items() if d == 0]
    seen = 0
    while queue:
        node = queue.pop()
        seen += 1
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    if seen != len(tasks):
        cyclic = sorted(k for k, d in indegree.items() if d > 0)
        raise PlanError(f"precedence cycle involving tasks: {', '.join(cyclic)}")


def create_plan(payload: dict) -> int:
    resources = [
        Resource(
            key=r["key"], name=r.get("name") or r["key"], capacity=r.get("capacity", 1)
        )
        for r in payload["resources"]
    ]
    resource_keys = {r.key for r in resources}
    if len(resource_keys) != len(resources):
        raise PlanError("duplicate resource key")
    tasks = []
    for t in payload["tasks"]:
        if t["resource_key"] not in resource_keys:
            raise PlanError(
                f"task '{t['key']}' uses unknown resource '{t['resource_key']}'"
            )
        tasks.append(
            Task(
                key=t["key"],
                name=t.get("name") or t["key"],
                duration=t["duration"],
                resource_key=t["resource_key"],
                demand=t.get("demand", 1),
                release=t.get("release", 0),
                deadline=t.get("deadline"),
                predecessors=tuple(t.get("predecessors", [])),
            )
        )
    task_keys = {t.key for t in tasks}
    if len(task_keys) != len(tasks):
        raise PlanError("duplicate task key")
    for t in tasks:
        for pred in t.predecessors:
            if pred not in task_keys:
                raise PlanError(f"task '{t.key}' has unknown predecessor '{pred}'")
            if pred == t.key:
                raise PlanError(f"task '{t.key}' depends on itself")
    _check_acyclic(tasks)
    downtime = [
        Downtime(
            resource_key=d["resource_key"],
            start=d["start"],
            end=d["end"],
            reason=d.get("reason", ""),
        )
        for d in payload.get("downtime", [])
    ]
    for d in downtime:
        if d.resource_key not in resource_keys:
            raise PlanError(f"downtime uses unknown resource '{d.resource_key}'")
        if d.end <= d.start:
            raise PlanError("downtime end must be after start")

    with db.connect() as conn:
        plan_id = conn.execute(
            "INSERT INTO plans (name, horizon_minutes) VALUES (%s, %s) RETURNING id",
            (payload["name"], payload["horizon_minutes"]),
        ).fetchone()["id"]
        for r in resources:
            conn.execute(
                "INSERT INTO resources (plan_id, key, name, capacity) VALUES (%s,%s,%s,%s)",
                (plan_id, r.key, r.name, r.capacity),
            )
        for t in tasks:
            conn.execute(
                """INSERT INTO tasks (plan_id, key, name, duration, resource_key,
                       demand, release_min, deadline_min)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    plan_id,
                    t.key,
                    t.name,
                    t.duration,
                    t.resource_key,
                    t.demand,
                    t.release,
                    t.deadline,
                ),
            )
        for t in tasks:
            for pred in t.predecessors:
                conn.execute(
                    "INSERT INTO predecessors (plan_id, task_key, pred_key) VALUES (%s,%s,%s)",
                    (plan_id, t.key, pred),
                )
        for d in downtime:
            conn.execute(
                """INSERT INTO downtime (plan_id, resource_key, start_min, end_min, reason)
                   VALUES (%s,%s,%s,%s,%s)""",
                (plan_id, d.resource_key, d.start, d.end, d.reason),
            )
    return plan_id


def load_problem(conn, plan_id: int) -> Problem:
    plan = conn.execute("SELECT * FROM plans WHERE id = %s", (plan_id,)).fetchone()
    if plan is None:
        raise NotFound(f"plan {plan_id} not found")
    resources = [
        Resource(key=r["key"], name=r["name"], capacity=r["capacity"])
        for r in conn.execute(
            "SELECT * FROM resources WHERE plan_id = %s ORDER BY key", (plan_id,)
        ).fetchall()
    ]
    preds: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT task_key, pred_key FROM predecessors WHERE plan_id = %s", (plan_id,)
    ).fetchall():
        preds.setdefault(row["task_key"], []).append(row["pred_key"])
    tasks = [
        Task(
            key=t["key"],
            name=t["name"],
            duration=t["duration"],
            resource_key=t["resource_key"],
            demand=t["demand"],
            release=t["release_min"],
            deadline=t["deadline_min"],
            predecessors=tuple(sorted(preds.get(t["key"], []))),
        )
        for t in conn.execute(
            "SELECT * FROM tasks WHERE plan_id = %s ORDER BY key", (plan_id,)
        ).fetchall()
    ]
    downtime = [
        Downtime(
            resource_key=d["resource_key"],
            start=d["start_min"],
            end=d["end_min"],
            reason=d["reason"],
        )
        for d in conn.execute(
            "SELECT * FROM downtime WHERE plan_id = %s ORDER BY id", (plan_id,)
        ).fetchall()
    ]
    return Problem(
        horizon=plan["horizon_minutes"],
        resources=resources,
        tasks=tasks,
        downtime=downtime,
    )


def get_plan(plan_id: int) -> dict:
    with db.connect() as conn:
        plan = conn.execute("SELECT * FROM plans WHERE id = %s", (plan_id,)).fetchone()
        if plan is None:
            raise NotFound(f"plan {plan_id} not found")
        problem = load_problem(conn, plan_id)
    return {
        "id": plan_id,
        "name": plan["name"],
        "horizon_minutes": problem.horizon,
        "resources": [
            {"key": r.key, "name": r.name, "capacity": r.capacity}
            for r in problem.resources
        ],
        "tasks": [
            {
                "key": t.key,
                "name": t.name,
                "duration": t.duration,
                "resource_key": t.resource_key,
                "demand": t.demand,
                "release": t.release,
                "deadline": t.deadline,
                "predecessors": list(t.predecessors),
            }
            for t in problem.tasks
        ],
        "downtime": [
            {
                "resource_key": d.resource_key,
                "start": d.start,
                "end": d.end,
                "reason": d.reason,
            }
            for d in problem.downtime
        ],
    }


def _persist_run(conn, plan_id, kind, result, disruptions, parent_run_id) -> int:
    run_id = conn.execute(
        """INSERT INTO runs (plan_id, kind, status, makespan, conflicts,
               disruptions, parent_run_id, solver)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (
            plan_id,
            kind,
            result.status,
            result.makespan,
            json.dumps(
                [
                    {"kind": c.kind, "description": c.description}
                    for c in result.conflicts
                ]
            ),
            json.dumps(disruptions),
            parent_run_id,
            result.solver,
        ),
    ).fetchone()["id"]
    for e in result.entries:
        conn.execute(
            "INSERT INTO entries (run_id, task_key, start_min, end_min) VALUES (%s,%s,%s,%s)",
            (run_id, e.task_key, e.start, e.end),
        )
    return run_id


def _solve_and_persist(plan_id, problem, kind, disruptions, parent_run_id) -> dict:
    result = solver.solve(problem)
    if result.entries:
        violations = validator.validate(problem, result.entries)
        if violations:
            raise RuntimeError(
                "solver produced a schedule the validator rejects: "
                + "; ".join(v.message for v in violations)
            )
    with db.connect() as conn:
        run_id = _persist_run(conn, plan_id, kind, result, disruptions, parent_run_id)
    return {
        "run_id": run_id,
        "kind": kind,
        "status": result.status,
        "solver": result.solver,
        "makespan": result.makespan,
        "entries": [
            {"task_key": e.task_key, "start": e.start, "end": e.end}
            for e in result.entries
        ],
        "conflicts": [
            {"kind": c.kind, "description": c.description} for c in result.conflicts
        ],
    }


def solve_plan(plan_id: int) -> dict:
    with db.connect() as conn:
        problem = load_problem(conn, plan_id)
    return _solve_and_persist(plan_id, problem, "solve", [], None)


def _latest_feasible_run(conn, plan_id: int) -> dict | None:
    return conn.execute(
        """SELECT * FROM runs WHERE plan_id = %s
             AND status IN ('optimal', 'feasible')
           ORDER BY id DESC LIMIT 1""",
        (plan_id,),
    ).fetchone()


def replan(plan_id: int, payload: dict) -> dict:
    """React to disruptions without disturbing completed work.

    Disruptions: {"type": "task_delay", "task_key", "extra_minutes"} extends
    a not-yet-completed task; {"type": "resource_down", "resource_key",
    "start", "end", "reason"} adds a downtime window. Tasks listed in
    completed_task_keys are pinned to their starts in the latest feasible
    schedule. The disruption is applied to the stored plan (durations and
    downtime are updated) so later solves see the same reality, and the
    response includes which tasks moved relative to the previous schedule.
    """
    disruptions = payload.get("disruptions", [])
    completed = payload.get("completed_task_keys", [])

    with db.connect() as conn:
        problem = load_problem(conn, plan_id)
        parent = _latest_feasible_run(conn, plan_id)
        if parent is None:
            raise PlanError("cannot replan: no feasible schedule yet, solve first")
        parent_entries = {
            row["task_key"]: Entry(row["task_key"], row["start_min"], row["end_min"])
            for row in conn.execute(
                "SELECT * FROM entries WHERE run_id = %s", (parent["id"],)
            ).fetchall()
        }

        task_keys = {t.key for t in problem.tasks}
        resource_keys = {r.key for r in problem.resources}
        for key in completed:
            if key not in task_keys:
                raise PlanError(f"completed task '{key}' is not in the plan")
        problem.pins = {key: parent_entries[key].start for key in completed}

        for d in disruptions:
            if d["type"] == "task_delay":
                key = d["task_key"]
                if key not in task_keys:
                    raise PlanError(f"delayed task '{key}' is not in the plan")
                if key in problem.pins:
                    raise PlanError(f"task '{key}' is completed; it cannot be delayed")
                if d["extra_minutes"] <= 0:
                    raise PlanError("extra_minutes must be positive")
                problem.tasks = [
                    Task(**{**t.__dict__, "duration": t.duration + d["extra_minutes"]})
                    if t.key == key
                    else t
                    for t in problem.tasks
                ]
                conn.execute(
                    "UPDATE tasks SET duration = duration + %s WHERE plan_id = %s AND key = %s",
                    (d["extra_minutes"], plan_id, key),
                )
            elif d["type"] == "resource_down":
                if d["resource_key"] not in resource_keys:
                    raise PlanError(f"unknown resource '{d['resource_key']}'")
                if d["end"] <= d["start"]:
                    raise PlanError("resource_down end must be after start")
                down = Downtime(
                    d["resource_key"], d["start"], d["end"], d.get("reason", "")
                )
                problem.downtime.append(down)
                conn.execute(
                    """INSERT INTO downtime (plan_id, resource_key, start_min, end_min, reason)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (plan_id, down.resource_key, down.start, down.end, down.reason),
                )
            else:
                raise PlanError(f"unknown disruption type '{d['type']}'")

    result = _solve_and_persist(plan_id, problem, "replan", disruptions, parent["id"])
    moved = [
        {
            "task_key": e["task_key"],
            "was_start": parent_entries[e["task_key"]].start,
            "now_start": e["start"],
        }
        for e in result["entries"]
        if parent_entries[e["task_key"]].start != e["start"]
    ]
    result["parent_run_id"] = parent["id"]
    result["moved_tasks"] = moved
    result["pinned_tasks"] = sorted(completed)
    return result


def latest_schedule(plan_id: int) -> dict:
    with db.connect() as conn:
        if (
            conn.execute("SELECT 1 FROM plans WHERE id = %s", (plan_id,)).fetchone()
            is None
        ):
            raise NotFound(f"plan {plan_id} not found")
        run = _latest_feasible_run(conn, plan_id)
        if run is None:
            raise NotFound(f"plan {plan_id} has no feasible schedule yet")
        entries = conn.execute(
            "SELECT * FROM entries WHERE run_id = %s ORDER BY start_min, task_key",
            (run["id"],),
        ).fetchall()
    return {
        "run_id": run["id"],
        "kind": run["kind"],
        "status": run["status"],
        "makespan": run["makespan"],
        "entries": [
            {"task_key": e["task_key"], "start": e["start_min"], "end": e["end_min"]}
            for e in entries
        ],
    }


def validate_entries(plan_id: int, raw_entries: list[dict]) -> dict:
    with db.connect() as conn:
        problem = load_problem(conn, plan_id)
    entries = [Entry(e["task_key"], e["start"], e["end"]) for e in raw_entries]
    violations = validator.validate(problem, entries)
    return {
        "valid": not violations,
        "violations": [{"code": v.code, "message": v.message} for v in violations],
    }
