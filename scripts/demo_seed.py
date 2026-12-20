"""Seed a demo plan and walk through solve -> disruption -> replan.

Synthetic data: six production batches moving through thaw, culture, feed,
harvest, and QC stations with limited parallel capacity. Run against a
live server:

    uvicorn planforge.api:app --port 8000
    python scripts/demo_seed.py [base_url]
"""

import json
import sys
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def call(method: str, path: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def show(title: str, result: dict) -> None:
    print(f"\n== {title}: status={result['status']} makespan={result['makespan']} min")
    for e in sorted(result["entries"], key=lambda e: (e["start"], e["task_key"])):
        print(f"  {e['start']:>5} - {e['end']:>5}  {e['task_key']}")
    for c in result.get("conflicts", []):
        print(f"  conflict [{c['kind']}] {c['description']}")
    for m in result.get("moved_tasks", []):
        print(f"  moved {m['task_key']}: {m['was_start']} -> {m['now_start']}")


def main() -> None:
    resources = [
        {"key": "thaw_station", "capacity": 1},
        {"key": "incubator_bank", "capacity": 3},
        {"key": "harvest_rig", "capacity": 1},
        {"key": "qc_bench", "capacity": 2},
    ]
    stages = [
        ("thaw", "thaw_station", 45),
        ("culture", "incubator_bank", 240),
        ("feed", "incubator_bank", 30),
        ("harvest", "harvest_rig", 60),
        ("qc", "qc_bench", 40),
    ]
    tasks = []
    for batch in range(6):
        prev = None
        for stage, resource, duration in stages:
            key = f"batch{batch}_{stage}"
            tasks.append(
                {
                    "key": key,
                    "duration": duration,
                    "resource_key": resource,
                    "release": batch * 30,
                    "predecessors": [prev] if prev else [],
                }
            )
            prev = key

    plan_id = call(
        "POST",
        "/plans",
        {
            "name": "demo: six batches",
            "horizon_minutes": 2880,
            "resources": resources,
            "tasks": tasks,
        },
    )["id"]
    print(f"created plan {plan_id}")

    show("initial solve", call("POST", f"/plans/{plan_id}/solve", {}))

    # Reality happens: batch0 culture runs long and the harvest rig goes
    # down for maintenance. batch0 thaw is already done and must not move.
    result = call(
        "POST",
        f"/plans/{plan_id}/replan",
        {
            "disruptions": [
                {
                    "type": "task_delay",
                    "task_key": "batch0_culture",
                    "extra_minutes": 90,
                },
                {
                    "type": "resource_down",
                    "resource_key": "harvest_rig",
                    "start": 400,
                    "end": 520,
                    "reason": "unplanned maintenance",
                },
            ],
            "completed_task_keys": ["batch0_thaw"],
        },
    )
    show("replan after delay + rig outage", result)


if __name__ == "__main__":
    main()
