from conftest import make_plan


def entries_by_key(result):
    return {e["task_key"]: e for e in result["entries"]}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_solve_precedence_chain_optimal(client):
    plan_id = make_plan(client)
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "optimal"
    assert result["solver"] == "ortools-cp-sat"
    assert result["makespan"] == 105  # 30 + 60 + 15, strictly serial
    e = entries_by_key(result)
    assert e["prep"]["start"] == 0
    assert e["process"]["start"] == 30
    assert e["inspect"]["start"] == 90
    assert e["inspect"]["end"] == 105


def test_single_capacity_resource_serializes_parallel_tasks(client):
    plan_id = make_plan(
        client,
        tasks=[
            {"key": "a", "duration": 40, "resource_key": "machine_a"},
            {"key": "b", "duration": 40, "resource_key": "machine_a"},
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "optimal"
    assert result["makespan"] == 80


def test_capacity_two_allows_overlap_but_not_triple_booking(client):
    plan_id = make_plan(
        client,
        resources=[{"key": "bench", "capacity": 2}],
        tasks=[
            {"key": k, "duration": 50, "resource_key": "bench"} for k in ("a", "b", "c")
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "optimal"
    assert result["makespan"] == 100  # two in parallel, third after


def test_demand_consumes_capacity_units(client):
    plan_id = make_plan(
        client,
        resources=[{"key": "bench", "capacity": 3}],
        tasks=[
            {"key": "big", "duration": 60, "resource_key": "bench", "demand": 2},
            {"key": "small1", "duration": 60, "resource_key": "bench", "demand": 2},
            {"key": "small2", "duration": 60, "resource_key": "bench", "demand": 1},
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    # big+small2 (3 units) can share; small1 (2 units) cannot join either
    # pairing with big, so optimal makespan is 120, not 60.
    assert result["status"] == "optimal"
    assert result["makespan"] == 120


def test_release_and_deadline_windows_respected(client):
    plan_id = make_plan(
        client,
        tasks=[
            {
                "key": "a",
                "duration": 30,
                "resource_key": "machine_a",
                "release": 100,
                "deadline": 200,
            }
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    e = entries_by_key(result)["a"]
    assert 100 <= e["start"] and e["end"] <= 200


def test_downtime_window_is_avoided(client):
    plan_id = make_plan(
        client,
        tasks=[{"key": "a", "duration": 60, "resource_key": "machine_a"}],
        downtime=[
            {
                "resource_key": "machine_a",
                "start": 0,
                "end": 90,
                "reason": "maintenance",
            }
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert entries_by_key(result)["a"]["start"] >= 90


def test_infeasible_deadline_names_the_window(client):
    plan_id = make_plan(
        client,
        tasks=[
            {
                "key": "a",
                "duration": 60,
                "resource_key": "machine_a",
                "release": 100,
                "deadline": 130,  # only 30 minutes for a 60-minute task
            }
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "infeasible"
    assert result["entries"] == []
    kinds = {c["kind"] for c in result["conflicts"]}
    assert "window" in kinds
    assert any("'a'" in c["description"] for c in result["conflicts"])


def test_infeasible_demand_over_capacity_names_the_resource(client):
    plan_id = make_plan(
        client,
        resources=[{"key": "bench", "capacity": 1}],
        tasks=[{"key": "a", "duration": 10, "resource_key": "bench", "demand": 2}],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "infeasible"
    assert any(
        c["kind"] == "capacity" and "bench" in c["description"]
        for c in result["conflicts"]
    )


def test_infeasible_chain_explains_precedence_and_window(client):
    plan_id = make_plan(
        client,
        tasks=[
            {"key": "a", "duration": 100, "resource_key": "machine_a"},
            {
                "key": "b",
                "duration": 100,
                "resource_key": "machine_a",
                "predecessors": ["a"],
                "deadline": 150,
            },
        ],
    )
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] == "infeasible"
    kinds = {c["kind"] for c in result["conflicts"]}
    assert "precedence" in kinds
    assert "window" in kinds


def test_validator_accepts_solver_output(client):
    plan_id = make_plan(client)
    result = client.post(f"/plans/{plan_id}/solve").json()
    check = client.post(
        f"/plans/{plan_id}/validate", json={"entries": result["entries"]}
    ).json()
    assert check == {"valid": True, "violations": []}


def test_validator_catches_capacity_violation(client):
    plan_id = make_plan(
        client,
        tasks=[
            {"key": "a", "duration": 40, "resource_key": "machine_a"},
            {"key": "b", "duration": 40, "resource_key": "machine_a"},
        ],
    )
    check = client.post(
        f"/plans/{plan_id}/validate",
        json={
            "entries": [
                {"task_key": "a", "start": 0, "end": 40},
                {"task_key": "b", "start": 10, "end": 50},  # overlaps a
            ]
        },
    ).json()
    assert check["valid"] is False
    assert {v["code"] for v in check["violations"]} == {"capacity"}


def test_validator_catches_precedence_deadline_and_missing(client):
    plan_id = make_plan(
        client,
        tasks=[
            {"key": "a", "duration": 30, "resource_key": "machine_a"},
            {
                "key": "b",
                "duration": 30,
                "resource_key": "machine_a",
                "predecessors": ["a"],
                "deadline": 50,
            },
            {"key": "c", "duration": 10, "resource_key": "machine_a"},
        ],
    )
    check = client.post(
        f"/plans/{plan_id}/validate",
        json={
            "entries": [
                {"task_key": "a", "start": 0, "end": 30},
                # starts before a ends AND ends after its deadline; c missing
                {"task_key": "b", "start": 20, "end": 50},
            ]
        },
    ).json()
    codes = {v["code"] for v in check["violations"]}
    assert "precedence" in codes
    assert "missing_task" in codes


def test_replan_task_delay_preserves_completed_work(client):
    plan_id = make_plan(client)
    first = client.post(f"/plans/{plan_id}/solve").json()
    assert entries_by_key(first)["prep"]["start"] == 0

    result = client.post(
        f"/plans/{plan_id}/replan",
        json={
            "disruptions": [
                {"type": "task_delay", "task_key": "process", "extra_minutes": 45}
            ],
            "completed_task_keys": ["prep"],
        },
    ).json()
    assert result["status"] == "optimal"
    assert result["parent_run_id"] == first["run_id"]
    assert result["pinned_tasks"] == ["prep"]
    e = entries_by_key(result)
    assert e["prep"]["start"] == 0  # completed work untouched
    assert e["process"]["end"] - e["process"]["start"] == 105  # 60 + 45
    assert e["inspect"]["start"] == e["process"]["end"]
    assert result["makespan"] == 150
    moved = {m["task_key"] for m in result["moved_tasks"]}
    assert "inspect" in moved and "prep" not in moved


def test_replan_resource_down_pushes_tasks_out_of_outage(client):
    plan_id = make_plan(
        client,
        resources=[
            {"key": "machine_a", "capacity": 1},
            {"key": "machine_b", "capacity": 1},
        ],
        tasks=[
            {"key": "a", "duration": 30, "resource_key": "machine_a"},
            {
                "key": "b",
                "duration": 60,
                "resource_key": "machine_b",
                "predecessors": ["a"],
            },
        ],
    )
    client.post(f"/plans/{plan_id}/solve")
    result = client.post(
        f"/plans/{plan_id}/replan",
        json={
            "disruptions": [
                {
                    "type": "resource_down",
                    "resource_key": "machine_b",
                    "start": 30,
                    "end": 150,
                    "reason": "unplanned maintenance",
                }
            ],
            "completed_task_keys": ["a"],
        },
    ).json()
    assert result["status"] == "optimal"
    e = entries_by_key(result)
    assert e["a"]["start"] == 0
    assert e["b"]["start"] >= 150  # waits out the outage


def test_replan_infeasible_reports_conflicts_and_keeps_old_schedule(client):
    plan_id = make_plan(
        client,
        tasks=[
            {
                "key": "a",
                "duration": 60,
                "resource_key": "machine_a",
                "deadline": 120,
            }
        ],
    )
    first = client.post(f"/plans/{plan_id}/solve").json()
    result = client.post(
        f"/plans/{plan_id}/replan",
        json={
            "disruptions": [
                {
                    "type": "resource_down",
                    "resource_key": "machine_a",
                    "start": 0,
                    "end": 100,
                    "reason": "outage",
                }
            ],
            "completed_task_keys": [],
        },
    ).json()
    # 60-minute task, deadline 120, machine down until 100: impossible.
    assert result["status"] == "infeasible"
    assert result["conflicts"], "infeasible replan must explain itself"
    kinds = {c["kind"] for c in result["conflicts"]}
    assert kinds & {"downtime", "capacity", "window"}
    # The last good schedule is still the one served.
    schedule = client.get(f"/plans/{plan_id}/schedule").json()
    assert schedule["run_id"] == first["run_id"]


def test_replan_before_any_solve_is_rejected(client):
    plan_id = make_plan(client)
    resp = client.post(
        f"/plans/{plan_id}/replan",
        json={"disruptions": [], "completed_task_keys": []},
    )
    assert resp.status_code == 422


def test_delaying_a_completed_task_is_rejected(client):
    plan_id = make_plan(client)
    client.post(f"/plans/{plan_id}/solve")
    resp = client.post(
        f"/plans/{plan_id}/replan",
        json={
            "disruptions": [
                {"type": "task_delay", "task_key": "prep", "extra_minutes": 10}
            ],
            "completed_task_keys": ["prep"],
        },
    )
    assert resp.status_code == 422


def test_precedence_cycle_rejected_at_create(client):
    resp = client.post(
        "/plans",
        json={
            "name": "cyclic",
            "horizon_minutes": 480,
            "resources": [{"key": "m", "capacity": 1}],
            "tasks": [
                {
                    "key": "a",
                    "duration": 10,
                    "resource_key": "m",
                    "predecessors": ["b"],
                },
                {
                    "key": "b",
                    "duration": 10,
                    "resource_key": "m",
                    "predecessors": ["a"],
                },
            ],
        },
    )
    assert resp.status_code == 422
    assert "cycle" in resp.json()["detail"]


def test_unknown_references_rejected_at_create(client):
    resp = client.post(
        "/plans",
        json={
            "name": "bad refs",
            "horizon_minutes": 480,
            "resources": [{"key": "m", "capacity": 1}],
            "tasks": [
                {"key": "a", "duration": 10, "resource_key": "nope"},
            ],
        },
    )
    assert resp.status_code == 422
    resp = client.post(
        "/plans",
        json={
            "name": "bad refs",
            "horizon_minutes": 480,
            "resources": [{"key": "m", "capacity": 1}],
            "tasks": [
                {
                    "key": "a",
                    "duration": 10,
                    "resource_key": "m",
                    "predecessors": ["ghost"],
                },
            ],
        },
    )
    assert resp.status_code == 422


def test_schedule_persists_and_runs_accumulate(client):
    plan_id = make_plan(client)
    first = client.post(f"/plans/{plan_id}/solve").json()
    schedule = client.get(f"/plans/{plan_id}/schedule").json()
    assert schedule["run_id"] == first["run_id"]
    assert schedule["makespan"] == 105
    second = client.post(f"/plans/{plan_id}/solve").json()
    assert second["run_id"] > first["run_id"]
    assert client.get(f"/plans/{plan_id}/schedule").json()["run_id"] == second["run_id"]


def test_larger_multi_resource_instance_solves_and_validates(client):
    # 4 resources, 6 batches x 5 stages = 30 tasks with stage precedence.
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
    plan_id = make_plan(client, horizon_minutes=2880, resources=resources, tasks=tasks)
    result = client.post(f"/plans/{plan_id}/solve").json()
    assert result["status"] in ("optimal", "feasible")
    assert len(result["entries"]) == 30
    check = client.post(
        f"/plans/{plan_id}/validate", json={"entries": result["entries"]}
    ).json()
    assert check["valid"] is True, check
