# planforge

A constraint-based scheduling planner: tasks with durations, dependencies,
resource capacities, and timing windows go in; a provably valid schedule
comes out — and when reality disrupts the plan (a task runs long, a machine
goes down), it replans around the work already done instead of starting
over.

Built with Python, FastAPI, PostgreSQL, and OR-Tools CP-SAT.

## The problem

Scheduling production work by hand breaks in predictable ways: two batches
booked onto the same station, a downstream step starting before its input
exists, a deadline missed because nobody noticed the queue. And the first
plan is never the plan that survives contact with the floor — a culture
runs 90 minutes long, a rig goes down for maintenance, and someone has to
re-sequence everything else without disturbing what already finished.

planforge models that directly:

- **Tasks** have a duration, run on one **resource** (machine, station,
  crew), consume `demand` units of its capacity, respect a release/deadline
  **timing window**, and wait for their **predecessors** to finish.
- **Resources** have a capacity (how much can run at once) and **downtime**
  windows when nothing can run.
- A **solve** finds a schedule minimizing makespan, or proves none exists
  and explains which constraints conflict.
- A **replan** takes disruptions (task delay, resource outage) plus the set
  of completed tasks, pins the completed work to its actual times, and
  re-solves the rest — reporting exactly which tasks moved.

## How it works

```
plan definition ──► PostgreSQL (plans, resources, tasks, predecessors, downtime)
                          │
        solve / replan ──►│  CP-SAT model (solver.py)
                          │    interval var per task
                          │    cumulative constraint per resource
                          │      (downtime = fixed full-capacity blockers)
                          │    precedence, windows, pins
                          │    objective: min makespan, earliest starts tie-break
                          ▼
                    independent validator (validator.py, no OR-Tools)
                          │  re-checks every constraint from plain data;
                          │  a schedule it rejects is never persisted
                          ▼
                    run record (runs + entries tables)
                       every attempt kept, including infeasible ones,
                       with conflicts and the disruptions it reacted to
```

Design choices worth noting:

- **Explainable infeasibility.** Every constraint group — a task's timing
  window, a precedence edge, a resource's capacity, a downtime window, a
  pin — is guarded by an assumption literal in the CP-SAT model. When the
  solver proves infeasibility, `SufficientAssumptionsForInfeasibility`
  returns a conflicting core, which planforge translates back into named
  constraints: *"timing window of task 'batch0_qc' (release 0, deadline
  120, duration 60)"* and *"downtime of resource 'harvest_rig' from minute
  0 to 100 (outage)"* — not a bare `INFEASIBLE`.
- **The validator shares no code with the solver.** It re-derives validity
  from the plan definition with a sweep line over resource load, so a
  modelling bug cannot rubber-stamp its own output. It is also exposed as
  `POST /plans/{id}/validate` for schedules produced elsewhere.
- **Replanning preserves completed work by construction.** Completed tasks
  become pin constraints at their scheduled starts; a delay applied to a
  completed task is rejected. Disruptions are written back to the stored
  plan (durations extended, downtime added) so later solves see the same
  reality, and each replan run links to the run it revised.
- **Optimal vs. feasible is reported honestly.** The solver runs with a
  10-second limit; if it finds a schedule but cannot prove optimality in
  time, the run is recorded as `feasible`, not `optimal`.
- **Structural errors fail fast.** Precedence cycles and unknown
  resource/predecessor references are rejected at plan creation (422),
  before they can become confusing solver results.

## API

| Endpoint | What it does |
|---|---|
| `POST /plans` | Create a plan (resources, tasks, downtime) |
| `GET /plans/{id}` | Read the plan definition |
| `POST /plans/{id}/solve` | Solve; returns entries, makespan, or conflicts |
| `POST /plans/{id}/replan` | Apply disruptions, pin completed tasks, re-solve; returns moved tasks |
| `GET /plans/{id}/schedule` | Latest feasible schedule |
| `POST /plans/{id}/validate` | Check an arbitrary schedule against every constraint |
| `GET /health` | Liveness |

Time is integer minutes from the start of the planning horizon.

```bash
curl -X POST localhost:8000/plans -H 'Content-Type: application/json' -d '{
  "name": "morning batches",
  "horizon_minutes": 480,
  "resources": [{"key": "incubator_bank", "capacity": 3},
                {"key": "qc_bench", "capacity": 2}],
  "tasks": [
    {"key": "batch0_culture", "duration": 240, "resource_key": "incubator_bank"},
    {"key": "batch0_qc", "duration": 40, "resource_key": "qc_bench",
     "predecessors": ["batch0_culture"], "deadline": 420}
  ]
}'
curl -X POST localhost:8000/plans/1/solve
curl -X POST localhost:8000/plans/1/replan -H 'Content-Type: application/json' -d '{
  "disruptions": [{"type": "resource_down", "resource_key": "qc_bench",
                   "start": 300, "end": 380, "reason": "maintenance"}],
  "completed_task_keys": ["batch0_culture"]
}'
```

## Demo

`scripts/demo_seed.py` seeds six synthetic production batches (thaw →
culture → feed → harvest → QC across four capacity-limited stations),
solves, then replans after a 90-minute culture delay and a harvest-rig
outage with the first thaw already completed:

```
== initial solve: status=optimal makespan=805 min
== replan after delay + rig outage: status=feasible makespan=920 min
  moved batch0_harvest: 315 -> 820
  ...
```

## Run it

```bash
docker compose up --build        # API on :8000, PostgreSQL 16 on :5432
python scripts/demo_seed.py
```

Or locally: `pip install -r requirements.txt`, point `DATABASE_URL` at a
PostgreSQL database, `uvicorn planforge.api:app`.

## Tests

22 pytest integration tests against a real PostgreSQL (no mocks): optimal
makespans for precedence chains and capacity/demand cases, window and
downtime respect, infeasibility explanations naming the conflicting
window/capacity/precedence, validator catching hand-corrupted schedules,
replan pinning completed work and waiting out outages, infeasible replan
keeping the last good schedule, cycle/reference rejection, run-history
persistence, and a 30-task multi-resource instance.

```bash
pip install -r requirements-dev.txt
DATABASE_URL=postgresql://planforge:planforge@127.0.0.1:5432/planforge pytest -q
```

## Limits, honestly

- One resource per task, finish-to-start precedence only, no setup/changeover
  times, no alternative routings, no shift calendars beyond downtime windows.
- Makespan is the only objective (with an earliest-start tie-break); no
  weighted tardiness, priorities, or cost model yet.
- The 10-second solver limit means large instances may return `feasible`
  rather than proven `optimal`; infeasibility explanations are a sufficient
  core, not guaranteed minimal.
- Demo data is synthetic; this is a planning engine, not connected to any
  real MES/LIMS.
