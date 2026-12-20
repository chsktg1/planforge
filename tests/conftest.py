import pytest
from fastapi.testclient import TestClient

from planforge import db
from planforge.api import app


@pytest.fixture(scope="session")
def client():
    db.init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def clean_db(client):
    with db.connect() as conn:
        conn.execute(
            "TRUNCATE entries, runs, downtime, predecessors, tasks, resources, plans "
            "RESTART IDENTITY CASCADE"
        )
    yield


def make_plan(client, **overrides):
    payload = {
        "name": "test plan",
        "horizon_minutes": 480,
        "resources": [{"key": "machine_a", "capacity": 1}],
        "tasks": [
            {"key": "prep", "duration": 30, "resource_key": "machine_a"},
            {
                "key": "process",
                "duration": 60,
                "resource_key": "machine_a",
                "predecessors": ["prep"],
            },
            {
                "key": "inspect",
                "duration": 15,
                "resource_key": "machine_a",
                "predecessors": ["process"],
            },
        ],
    }
    payload.update(overrides)
    resp = client.post("/plans", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]
